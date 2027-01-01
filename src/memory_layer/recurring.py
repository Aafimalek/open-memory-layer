"""Monthly payments to observed facts.

The rows of one category are grouped by payee and split into streams. A stream is one obligation
paid month after month, and every run of equal amounts in it becomes one fact. Amount and timing
decide, because narrations vary.
"""

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from itertools import groupby, pairwise
from statistics import median

from memory_layer.categorise import purpose_words
from memory_layer.models import Category, Evidence, FactType, Family, Op, Transaction, Value
from memory_layer.naming import GENERIC, RAILS, make_key, payee_name
from memory_layer.when import add_months, month_end

Rows = list[Transaction]
"""Payments in date order, never empty unless a docstring says so."""

SAME_AMOUNT = 0.02
MIN_GAP_DAYS = 20
"""Two payments closer than this cannot be two months of one obligation."""
HANDOVER_DAYS = 7
"""How long an old employer or landlord may still be paid after the new one starts."""
GRACE_DAYS = 10
MIN_PAY_PAISE = 1_000_00
"""A salary or rent below this is a test payment or a trick, not a fact about someone's life."""

_YEARLY = re.compile(r"\bANNUAL(?:LY)?\b|\bYEARLY\b|\b(?:12|1) ?(?:MONTHS|MTHS|YR|YEAR)\b")
# Key family, the words that prove a monthly payment on their own, and the label of the fact.
_BRANDED = {
    Category.EMI: (Family.EMI, re.compile(r"\bEMI\b"), "loan"),
    Category.INVESTMENT: (Family.SIP, re.compile(r"\bSIP\b"), "sip"),
    Category.SUBSCRIPTION: (Family.SUBSCRIPTION, re.compile(r"\b(?:SUBSCRIPTION|MEMBERSHIP)\b"), "subscription"),
    Category.CARD_PAYMENT: (Family.CREDIT_CARD, re.compile(r"\b(?:CARD|CREDITCARD|CC)\b"), "credit card"),
}
_GYM = re.compile(r"\bGYM\b")
_LOAN_KINDS = {
    "personal loan": re.compile(r"\b(?:PL|PERSONAL)\b"),
    "home loan": re.compile(r"\b(?:HL|HOME(?! CREDIT)|HOUSING)\b"),
    "car loan": re.compile(r"\b(?:CAR|AUTO(?! ?(?:DEBIT|PAY))|AL|VEHICLE)\b"),
}


def observe(rows: list[Transaction], as_of: date) -> list[Evidence]:
    """What one user's categorised rows show on `as_of`. Later rows are ignored."""
    seen = sorted((r for r in rows if r.date <= as_of), key=lambda r: r.date)
    # A yearly charge read as a monthly fact would count twelve times.
    seen = [r for r in seen if not _YEARLY.search(purpose_words(r.description))]

    found = _salary_facts([r for r in seen if r.category is Category.SALARY])
    rent = _single_stream([r for r in seen if r.category is Category.RENT], Category.RENT)
    found += _amount_facts("rent_amount", rent, "rent")
    for category in _BRANDED:
        for payments in _by_payee([r for r in seen if r.category is category and r.payee], category):
            found += _branded_facts(payments, category, as_of)
    return sorted(found, key=lambda e: (e.key, e.effective_from, e.op))


# --- One category to facts


def _salary_facts(rows: Rows) -> list[Evidence]:
    stream = _single_stream(rows, Category.SALARY)
    employers = [list(run) for _, run in groupby(stream, key=lambda r: r.payee)]
    found = _amount_facts("salary_amount", stream, "salary")
    for run in employers:
        name = run[0].payee
        if not set(name.upper().split()) <= RAILS | GENERIC:  # "NEFT CR SALARY JUL" names no employer
            found.append(_fact("employer", name, run, "employer"))
    for day, run in _payday_runs(employers):
        found.append(_fact("salary_day", day, run, "salary"))
    return found


def _branded_facts(payments: Rows, category: Category, as_of: date) -> list[Evidence]:
    """Facts for one lender, fund, service, or card.

    Two obligations to one payee, such as a home loan and a car loan from one bank, get separate
    keys: the older one keeps `emi:<brand>` and the next becomes `emi:<brand>_2`.
    """
    family, proof, label = _BRANDED[category]
    key = make_key(family, payments[0].payee)
    if category is Category.CARD_PAYMENT:  # bills differ every month, so only the card itself is a fact
        proven = len(_months(payments)) > 1 and _all_say(proof, payments)
        return [_fact(key, "active", payments, label)] if proven else []

    streams = [s for s in _streams(payments) if _all_say(proof, s) or _is_monthly(s)]
    # Next to a stream that repeats, a single payment is a fee or a top-up.
    streams = [s for s in streams if len(s) > 1] or streams
    streams.sort(key=lambda s: (s[0].date, -s[0].amount_paise))
    found = []
    for number, stream in enumerate(streams, start=1):
        stream_key = key if number == 1 else f"{key}_{number}"
        if category is Category.EMI:
            label = loan_kind(stream)
        elif _all_say(_GYM, stream):  # the key holds only the brand, but people say "my gym"
            label = "gym membership"
        found += _amount_facts(stream_key, stream, label)
        found += _lapse(stream_key, stream, label, as_of)
    return found


def loan_kind(rows: Rows) -> str:
    """ "home loan" and so on when the bank narrations say so, else "loan". `rows` may be empty."""
    words = " ".join(purpose_words(r.description) for r in rows)
    for kind, pattern in _LOAN_KINDS.items():
        if pattern.search(words):
            return kind
    return "loan"


# --- Rows to streams


def _single_stream(rows: Rows, category: Category) -> Rows:
    """The one salary or rent stream, or []. A new employer or landlord continues it.

    Someone paid alongside the main payee is left out: the key holds one value, and a side
    income or a bonus must not look like a change.
    """
    named = [replace(r, payee=payee_name(r.description)) for r in rows if r.amount_paise >= MIN_PAY_PAISE]
    parts = [stream for payments in _by_payee(named, category) for stream in _streams(payments)]
    stream: Rows = []
    for part in sorted(parts, key=lambda p: p[0].date):
        if not _clash(stream, part):
            stream = sorted(stream + part, key=lambda r: r.date)
            continue
        # Both were paid in one month. Either the new one takes over from there, or the bigger one wins.
        is_change = part[0].payee != stream[-1].payee or len(part) > 1
        overlap = (stream[-1].date - part[0].date).days
        if is_change and part[-1].date > stream[-1].date and overlap <= HANDOVER_DAYS:
            stream = [r for r in stream if r.date < part[0].date] + part
        else:
            stream = max(stream, part, key=_weight)
    return stream


def _by_payee(rows: Rows, category: Category) -> list[Rows]:
    """One group per payee. A payee known under two names is one group, and its rows take the first name."""
    names = _join([[r] for r in rows], lambda a, b: a[0].payee == b[0].payee)
    groups = _join(names, lambda a, b: _same_payee(a, b, category))
    return [[replace(r, payee=group[0].payee) for r in group] for group in groups]


def _same_payee(a: Rows, b: Rows, category: Category) -> bool:
    """Do two names stand for one obligation?

    An equal price alone is not enough: leaving one service for another at the same price is
    two subscriptions. A loan is different, because its instalment is an odd amount fixed for years.
    """
    single = category in (Category.SALARY, Category.RENT)
    if single and _is_short_form(a[0].payee, b[0].payee):
        return True
    if _clash(a, b):
        return False
    if category is Category.CARD_PAYMENT:
        return _share_word(a, b)
    if not any(_near(x, y) for x in a for y in b):
        return False
    in_turns = max(a[0].date, b[0].date) <= min(a[-1].date, b[-1].date)
    if in_turns or category is Category.EMI:
        return True
    # "Kaveri Labs" and "Kaveri Foods" share a word but are two employers.
    return not single and _share_word(a, b)


def _is_short_form(a: str, b: str) -> bool:
    """True for "Acme Tech" and "Acme Technologies", in either order."""
    return all(x.startswith(y) or y.startswith(x) for x, y in zip(a.split(), b.split(), strict=False))


def _share_word(a: Rows, b: Rows) -> bool:
    names_a = " ".join(payee_name(r.description) for r in a).upper().split()
    names_b = " ".join(payee_name(r.description) for r in b).upper().split()
    shared = (set(names_a) & set(names_b)) - RAILS - GENERIC
    return any(len(word) > 1 for word in shared)


def _streams(payments: Rows) -> list[Rows]:
    """Splits one payee's rows into obligations that run side by side. Weekly payments are dropped.

    Rows of one amount belong together. Two amounts are one stream when they never fall in the
    same month (a price change) and separate streams when they do (two loans, or a salary and a bonus).
    """
    amounts = _join([[r] for r in payments], lambda a, b: _near(a[0], b[0]))
    amounts.sort(key=_weight, reverse=True)
    streams = _join(amounts, lambda a, b: not _clash(a, b))
    return [s for s in streams if len(s) <= 2 or len(s) < 2 * len(_months(s))]


def _join(parts: list[Rows], same: Callable[[Rows, Rows], bool]) -> list[Rows]:
    """Adds each part to the first group that is the `same`, or starts a new group with it."""
    groups: list[Rows] = []
    for part in parts:
        for i, group in enumerate(groups):
            if same(group, part):
                groups[i] = sorted(group + part, key=lambda r: r.date)
                break
        else:
            groups.append(part)
    return groups


def _is_monthly(stream: Rows) -> bool:
    """Proof by amount and timing: some amount comes twice in a row, about a month apart."""
    months = _months(stream)
    if len(months) < 2 or not any(_near(a, b) for a, b in pairwise(stream)):
        return False
    gaps = [(b - a).days for a, b in pairwise(months)]
    # One missed month does not end a stream, so a gap of two months counts as two gaps of one.
    return 26 <= median(gap / 2 if gap > 52 else gap for gap in gaps) <= 35


def _months(rows: Rows) -> list[date]:
    """One date per monthly payment. A repeat within `MIN_GAP_DAYS` is a second try, not a new month."""
    kept = [rows[0].date]
    for row in rows[1:]:
        if (row.date - kept[-1]).days >= MIN_GAP_DAYS:
            kept.append(row.date)
    return kept


def _clash(a: Rows, b: Rows) -> bool:
    """True when both were paid in the same month, which one obligation never is."""
    return any(abs((x.date - y.date).days) < MIN_GAP_DAYS for x in a for y in b)


def _near(a: Transaction, b: Transaction) -> bool:
    return abs(a.amount_paise - b.amount_paise) <= SAME_AMOUNT * a.amount_paise


def _all_say(pattern: re.Pattern[str], rows: Rows) -> bool:
    return all(pattern.search(purpose_words(r.description)) for r in rows)


def _weight(rows: Rows) -> tuple[int, int]:
    return len(rows), sum(r.amount_paise for r in rows)


# --- Streams to runs of one value, and runs to facts


def _amount_facts(key: str, stream: Rows, label: str) -> list[Evidence]:
    """One fact per run of equal amounts. Its value is the latest payment, in rupees."""
    runs: list[Rows] = []
    for row in stream:
        if runs and _near(runs[-1][0], row):
            runs[-1].append(row)
        else:
            runs.append([row])
    found = []
    for run in runs:
        paise = run[-1].amount_paise
        found.append(_fact(key, paise // 100 if paise % 100 == 0 else paise / 100, run, label))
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


def _lapse(key: str, stream: Rows, label: str, as_of: date) -> list[Evidence]:
    """The end of a stream that missed a payment. It is known, and recorded, once the grace period is over."""
    due = add_months(stream[-1].date, 1)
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
            source=(stream[-1].txn_id,),
            confidence=0.6,
            label=label,
        )
    ]


# --- The day of month a salary comes


def _payday_runs(employers: list[Rows]) -> list[tuple[int, Rows]]:
    """Each usual payday and the payments it covers. One employer's move to a new day needs two payments."""
    runs: list[Rows] = []
    for rows in employers:
        start = 0
        for i in range(1, len(rows) - 1):
            usual = _usual_day(rows[start:i])
            if all(abs((r.date - _payday_near(usual, r.date)).days) > 2 for r in rows[i : i + 2]):
                runs.append(rows[start:i])
                start = i
        runs.append(rows[start:])

    found: list[tuple[int, Rows]] = []
    for run in runs:
        day = _usual_day(run)
        if found and found[-1][0] == day:
            found[-1] = (day, found[-1][1] + run)
        else:
            found.append((day, run))
    return found


def _usual_day(rows: Rows) -> int:
    """The day of month that explains most payments, exactly or as a weekend shift of up to two days."""
    paid = [r.date for r in rows]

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
