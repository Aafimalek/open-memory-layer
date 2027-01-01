"""Monthly payments to observed facts.

Rows become streams (one obligation paid month after month), and each stream becomes one
Evidence per run of equal values. Amount and timing decide, because narrations vary.
"""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from statistics import median

from memory_layer.categorise import purpose_words
from memory_layer.models import Category, Evidence, FactType, Family, Op, Transaction, Value
from memory_layer.naming import GENERIC, RAILS, make_key, payee_name
from memory_layer.when import add_months, month_end

Rows = list[Transaction]
"""Payments in date order, never empty."""

SAME_AMOUNT = 0.02
MIN_GAP_DAYS = 20
"""Two payments closer than this cannot be two months of one obligation."""
HANDOVER_DAYS = 7
"""How long an old employer or landlord may still be paid after the new one starts."""
GRACE_DAYS = 10

MIN_PAY_PAISE = 1_000_00
"""A salary or rent below this is a test payment or a trick, not a fact about someone's life."""
_YEARLY = re.compile(r"\bANNUAL(?:LY)?\b|\bYEARLY\b|\b(?:12|1) ?(?:MONTHS|MTHS|YR|YEAR)\b", re.IGNORECASE)

_BRANDED = {
    Category.EMI: Family.EMI,
    Category.INVESTMENT: Family.SIP,
    Category.SUBSCRIPTION: Family.SUBSCRIPTION,
    Category.CARD_PAYMENT: Family.CREDIT_CARD,
}
# Words that say on their own that a payment repeats every month.
_NAMED = {
    Family.EMI: re.compile(r"\bEMI\b"),
    Family.SIP: re.compile(r"\bSIP\b"),
    Family.SUBSCRIPTION: re.compile(r"\b(?:SUBSCRIPTION|MEMBERSHIP)\b"),
    Family.CREDIT_CARD: re.compile(r"\b(?:CARD|CREDITCARD|CC)\b"),
}
_LABELS = {Family.SIP: "sip", Family.SUBSCRIPTION: "subscription", Family.CREDIT_CARD: "credit card"}
_LOAN_KINDS = (
    ("personal loan", re.compile(r"\b(?:PL|PERSONAL)\b")),
    ("home loan", re.compile(r"\b(?:HL|HOME(?! CREDIT)|HOUSING)\b")),
    ("car loan", re.compile(r"\b(?:CAR|AUTO(?! ?(?:DEBIT|PAY))|AL|VEHICLE)\b")),
)


def observe(rows: list[Transaction], as_of: date) -> list[Evidence]:
    """What one user's categorised rows show on `as_of`. Later rows are ignored.

    Two obligations to one payee, such as a home loan and a car loan from one bank, get separate
    keys: the older one keeps `emi:<brand>` and the next becomes `emi:<brand>_2`.
    """
    seen = sorted((r for r in rows if r.date <= as_of and not _is_yearly(r)), key=lambda r: r.date)
    found = _salary([r for r in seen if r.category is Category.SALARY])
    found += _rent([r for r in seen if r.category is Category.RENT])
    for category, family in _BRANDED.items():
        for group in _by_brand([r for r in seen if r.category is category and r.payee], family):
            found += _branded(group, family, as_of)
    return sorted(found, key=lambda e: (e.key, e.effective_from, e.op))


# --- Facts per family


def _salary(rows: Rows) -> list[Evidence]:
    stream = _single_stream(rows)
    if not stream:
        return []
    employers = _runs(stream, lambda first, row: first.payee == row.payee)
    found = [_fact("employer", e[0].payee, e, "employer") for e in employers if not _is_bank_wording(e[0].payee)]
    found += [_fact("salary_amount", _amount(run), run, "salary") for run in _amount_runs(stream)]
    return found + [_fact("salary_day", day, run, "salary") for day, run in _payday_runs(employers)]


def _rent(rows: Rows) -> list[Evidence]:
    return [_fact("rent_amount", _amount(run), run, "rent") for run in _amount_runs(_single_stream(rows))]


def _branded(group: Rows, family: Family, as_of: date) -> list[Evidence]:
    key = make_key(family, group[0].payee)
    if family is Family.CREDIT_CARD:
        proven = len(_months(group)) > 1 and _is_named(group, family)
        return [_fact(key, "active", group, _LABELS[family])] if proven else []

    tracks = [t for t in _tracks(group) if _repeats(t, family)]
    if any(len(t) > 1 for t in tracks):
        tracks = [t for t in tracks if len(t) > 1]
    tracks.sort(key=lambda t: (t[0].date, -t[0].amount_paise))
    found = []
    for number, track in enumerate(tracks, start=1):
        track_key = key if number == 1 else f"{key}_{number}"
        label = _LABELS.get(family) or loan_kind(track)
        found += [_fact(track_key, _amount(run), run, label) for run in _amount_runs(track)]
        found += _lapse(track_key, track, label, as_of)
    return found


def _fact(key: str, value: Value, run: Rows, label: str) -> Evidence:
    return Evidence(
        key=key,
        value=value,
        origin=FactType.OBSERVED,
        effective_from=run[0].date,
        last_seen=run[-1].date,
        recorded_at=datetime.combine(run[-1].date, time()),
        source=tuple(r.txn_id for r in run),
        confidence={1: 0.70, 2: 0.90}.get(len(run), 0.95),
        label=label,
    )


def _lapse(key: str, track: Rows, label: str, as_of: date) -> list[Evidence]:
    """Known only once the grace period is over, so that is when it is recorded."""
    due = add_months(track[-1].date, 1)
    noticed = due + timedelta(days=GRACE_DAYS + 1)
    if as_of < noticed:
        return []
    return [
        Evidence(
            key=key,
            op=Op.END,
            value=None,
            origin=FactType.INFERRED,
            effective_from=due,
            recorded_at=datetime.combine(noticed, time()),
            source=(track[-1].txn_id,),
            confidence=0.6,
            label=label,
        )
    ]


def loan_kind(track: Rows) -> str:
    """ "home loan" and so on when the bank narrations say so, else "loan"."""
    words = " ".join(purpose_words(r.description) for r in track)
    return next((kind for kind, pattern in _LOAN_KINDS if pattern.search(words)), "loan")


def _is_yearly(row: Transaction) -> bool:
    """A yearly charge is no monthly fact. Reading it as one would multiply it by twelve."""
    return bool(_YEARLY.search(purpose_words(row.description)))


def _is_bank_wording(name: str) -> bool:
    """True when the narration named no employer, as in "NEFT CR SALARY JUL"."""
    return set(name.upper().split()) <= RAILS | GENERIC


# --- Rows to streams


def _single_stream(rows: Rows) -> Rows:
    """The one salary or rent stream. A new employer or landlord continues it.

    Someone paid alongside the main payee is left out: the key holds one value, and a side
    income or a bonus must not look like a change.
    """
    named = [replace(r, payee=payee_name(r.description)) for r in rows if r.amount_paise >= MIN_PAY_PAISE]
    groups = _merge(named, lambda a, b: _same_name(a[0].payee, b[0].payee) or _alternate(a, b))
    parts = [t for g in groups for t in _tracks(g) if not _too_frequent(t)]
    stream: Rows = []
    for part in sorted(parts, key=lambda t: t[0].date):
        if not stream or not _clash(stream, part):
            stream = _in_order(stream + part)
        elif _takes_over(stream, part):
            stream = [r for r in stream if r.date < part[0].date] + part
        else:
            stream = max(stream, part, key=_weight)
    return stream


def _takes_over(old: Rows, new: Rows) -> bool:
    still_paid = (old[-1].date - new[0].date).days
    is_change = new[0].payee != old[-1].payee or len(new) > 1
    return is_change and new[-1].date > old[-1].date and still_paid <= HANDOVER_DAYS


def _by_brand(rows: Rows, family: Family) -> list[Rows]:
    """One group per brand. Brands merge only when the rows show one obligation under two names.

    An equal price alone is not enough: leaving one service for another at the same price is
    two subscriptions. A loan is different, because its instalment is an odd amount fixed for years.
    """

    def same(a: Rows, b: Rows) -> bool:
        if _clash(a, b):
            return False
        if family is Family.CREDIT_CARD:
            return _share_word(a, b)
        return _alternate(a, b) or (_share_amount(a, b) and (family is Family.EMI or _share_word(a, b)))

    return _merge(rows, same)


def _merge(rows: Rows, same: Callable[[Rows, Rows], bool]) -> list[Rows]:
    """Groups rows by payee, then joins groups that are `same`. All rows take the first payee's name."""
    by_payee: dict[str, Rows] = {}
    for row in rows:
        by_payee.setdefault(row.payee, []).append(row)
    groups: list[Rows] = []
    for new in by_payee.values():
        match = next((i for i, group in enumerate(groups) if same(group, new)), None)
        if match is None:
            groups.append(new)
        else:
            name = groups[match][0].payee
            groups[match] = _in_order(groups[match] + [replace(r, payee=name) for r in new])
    return groups


def _tracks(rows: Rows) -> list[Rows]:
    """Splits one payee's rows into obligations that run side by side.

    Rows of one amount belong together. Two amounts are one track when they never fall in the
    same month (a price change) and separate tracks when they do (two loans, or a salary and a bonus).
    """
    levels: list[Rows] = []
    for row in rows:
        level = next((lv for lv in levels if _near(lv[0], row)), None)
        if level:
            level.append(row)
        else:
            levels.append([row])
    tracks: list[Rows] = []
    for level in sorted(levels, key=_weight, reverse=True):
        match = next((i for i, track in enumerate(tracks) if not _clash(track, level)), None)
        if match is None:
            tracks.append(level)
        else:
            tracks[match] = _in_order(tracks[match] + level)
    return tracks


def _repeats(track: Rows, family: Family) -> bool:
    """Words such as EMI or SIP prove a monthly payment. Without them, amount and timing must."""
    if _too_frequent(track):
        return False
    if _is_named(track, family):
        return True
    months = _months(track)
    if len(months) < 2 or len(_amount_runs(track)) == len(track):
        return False
    gaps = [(b - a).days for a, b in pairwise(months)]
    # One missed month does not end a stream, so a gap of two months counts as two gaps of one.
    return 26 <= median(gap / 2 if gap > 52 else gap for gap in gaps) <= 35


def _too_frequent(track: Rows) -> bool:
    """Weekly or fortnightly payments: one of them is not the monthly amount."""
    return len(track) > 2 and len(track) >= 2 * len(_months(track))


def _months(rows: Rows) -> list[date]:
    """One date per monthly payment. A repeat within `MIN_GAP_DAYS` is a second try, not a new month."""
    kept = [rows[0].date]
    for row in rows[1:]:
        if (row.date - kept[-1]).days >= MIN_GAP_DAYS:
            kept.append(row.date)
    return kept


# --- Comparing rows


def _near(a: Transaction, b: Transaction) -> bool:
    return abs(a.amount_paise - b.amount_paise) <= SAME_AMOUNT * a.amount_paise


def _clash(a: Rows, b: Rows) -> bool:
    return any(abs((x.date - y.date).days) < MIN_GAP_DAYS for x in a for y in b)


def _alternate(a: Rows, b: Rows) -> bool:
    """One obligation under two names: the same amount, in turns, never both in a month."""
    in_turns = max(a[0].date, b[0].date) <= min(a[-1].date, b[-1].date)
    return in_turns and _share_amount(a, b) and not _clash(a, b)


def _share_amount(a: Rows, b: Rows) -> bool:
    return any(_near(x, y) for x in a for y in b)


def _share_word(a: Rows, b: Rows) -> bool:
    return bool(_name_words(a) & _name_words(b))


def _name_words(rows: Rows) -> set[str]:
    return {w for r in rows for w in payee_name(r.description).upper().split() if len(w) > 1} - RAILS - GENERIC


def _same_name(a: str, b: str) -> bool:
    """True when one name is a shortened form of the other: "Acme Tech" and "Acme Technologies"."""
    return all(x.startswith(y) or y.startswith(x) for x, y in zip(a.split(), b.split(), strict=False))


def _is_named(rows: Rows, family: Family) -> bool:
    return all(_NAMED[family].search(purpose_words(r.description)) for r in rows)


def _weight(rows: Rows) -> tuple[int, int]:
    return len(rows), sum(r.amount_paise for r in rows)


def _in_order(rows: Rows) -> Rows:
    return sorted(rows, key=lambda r: r.date)


# --- Streams to runs of one value


def _runs(rows: Rows, same: Callable[[Transaction, Transaction], bool]) -> list[Rows]:
    runs: list[Rows] = []
    for row in rows:
        if runs and same(runs[-1][0], row):
            runs[-1].append(row)
        else:
            runs.append([row])
    return runs


def _amount_runs(rows: Rows) -> list[Rows]:
    return _runs(rows, _near)


def _amount(run: Rows) -> int | float:
    """Rupees of the latest payment, which may differ from the first by less than 2%."""
    paise = run[-1].amount_paise
    return paise // 100 if paise % 100 == 0 else paise / 100


def _payday_runs(employers: list[Rows]) -> list[tuple[int, Rows]]:
    """The usual day of month and the payments it covers. An employer's move to a new day needs two payments."""
    found: list[tuple[int, Rows]] = []
    for rows in employers:
        for run in _split_at_new_payday(rows):
            day = _usual_day([r.date for r in run])
            if found and found[-1][0] == day:
                found[-1] = (day, found[-1][1] + run)
            else:
                found.append((day, run))
    return found


def _split_at_new_payday(rows: Rows) -> list[Rows]:
    for i in range(1, len(rows) - 1):
        usual = _usual_day([r.date for r in rows[:i]])
        if all(abs((r.date - _payday_near(usual, r.date)).days) > 2 for r in rows[i : i + 2]):
            return [rows[:i], *_split_at_new_payday(rows[i:])]
    return [rows]


def _usual_day(paid: list[date]) -> int:
    """The day of month that explains most payments, exactly or as a weekend shift of up to two days."""

    def explains(day: int) -> int:
        score = 0
        for when in paid:
            nominal = _payday_near(day, when)
            if when == nominal:
                score += 2
            elif nominal.weekday() >= 5 and abs((when - nominal).days) <= 2:
                score += 1
        return score

    best = max((when.day for when in paid), key=explains)
    return 30 if best == 31 and any(when.day == 30 for when in paid) else best


def _payday_near(day: int, when: date) -> date:
    """The payday closest to `when`. Short months pay on their last day, so the 30th is 28 February."""
    firsts = [add_months(when.replace(day=1), n) for n in (-1, 0, 1)]
    return min((f.replace(day=min(day, month_end(f).day)) for f in firsts), key=lambda d: abs((d - when).days))
