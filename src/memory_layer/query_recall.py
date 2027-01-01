"""Stored facts in words: which ones a call means, and what each says with its status and dates."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from memory_layer.models import Category, FactType, Family, MemoryRecord, QueryCall, Status
from memory_layer.money import rupees
from memory_layer.naming import brand, make_key, phrase, split_key, subject_hash
from memory_layer.query_base import Ledger, Missing, QueryResult, day_text, forgot_text, left_out_text, listed
from memory_layer.query_match import key_noun, quoted, read_key, search_words, words_in

Facts = dict[str, list[MemoryRecord]]
"""Every version of each key, oldest first."""

MONTHLY = frozenset(
    {Family.SALARY_AMOUNT, Family.RENT_AMOUNT, Family.EMI, Family.SIP, Family.SUBSCRIPTION, Family.CREDIT_CARD}
)
CATEGORY_FAMILY = {
    Category.SALARY: Family.SALARY_AMOUNT,
    Category.RENT: Family.RENT_AMOUNT,
    Category.EMI: Family.EMI,
    Category.INVESTMENT: Family.SIP,
    Category.SUBSCRIPTION: Family.SUBSCRIPTION,
    Category.CARD_PAYMENT: Family.CREDIT_CARD,
}
_LOAN_FAMILIES = (Family.LOAN, Family.EMI, Family.EMI_REMAINING, Family.HOME_LOAN_PAYER)
_ORDER = (Status.CONFLICT, Status.CURRENT, Status.SCHEDULED, Status.CANCELLED, Status.SUPERSEDED)
_MAX_LENGTH = 340
"""Characters of fact sentences in one result. With the closing line that is close to 120 tokens."""


# --- Which facts


@dataclass(frozen=True, slots=True)
class Found:
    facts: Facts
    nearest: str | None = None
    """Said first when nothing fits and these are only related facts."""
    left_out: str | None = None
    """Said last when a forgotten topic would have been among them."""


def facts_for(ledger: Ledger, call: QueryCall) -> Found:
    """The facts a call means. Raises when nothing is stored.

    Tries the exact key, then the bare family, then shared words, then the rest of the family.
    """
    facts: Facts = {}
    for record in sorted(ledger.records, key=lambda r: r.valid_from or date.min):
        facts.setdefault(record.key, []).append(record)
    family = CATEGORY_FAMILY.get(call.category, call.category) if call.category else None
    asks = [call.key] if call.key else [ask for ask in (call.text, family) if ask]
    if not asks:
        if not facts:
            raise Missing("I have nothing stored about you yet.")
        return Found(facts)
    subject = read_key(asks[0])[1] or asks[0]
    nothing = f"I have nothing stored about {quoted(subject)}."
    nearest = f"{nothing} These facts are the closest."
    for asked in asks:
        forgotten = forgotten_labels(ledger, asked)
        found, exact = _matching(ledger, facts, asked)
        if forgotten and not (found and exact):
            raise Missing(forgot_text(forgotten))
        if found:
            left_out = left_out_text(forgotten) if forgotten else None
            return Found(found, None if exact and asked == asks[0] else nearest, left_out)
    related = {key: facts[key] for key in facts if split_key(key)[0] is read_key(asks[0])[0]}
    if not related:
        raise Missing(nothing)
    return Found(related, nearest)


def _matching(ledger: Ledger, facts: Facts, asked: str) -> tuple[Facts, bool]:
    """The facts that fit best, and whether they fit every word asked. "Car loan" only half fits a home loan."""
    family, subject = read_key(asked)
    if family and not subject:
        wanted = _LOAN_FAMILIES if family is Family.LOAN else (family,)
        return {key: facts[key] for key in facts if split_key(key)[0] in wanted}, True
    if family and (brand(subject) or phrase(subject)) and (key := make_key(family, subject)) in facts:
        return {key: facts[key]}, True
    words = search_words(subject)
    narrations = {row.txn_id: row.description for row in ledger.rows()}
    names = {key: words_in(split_key(key)[1] if family else key) for key in facts}
    hits, exact = _best(names, words)
    if not exact:
        for key, records in facts.items():
            names[key] |= words_in(" ".join(narrations.get(i, "") for record in records for i in record.source))
        hits, exact = _best(names, words)
    same_family = [key for key in hits if split_key(key)[0] is family]
    return {key: facts[key] for key in same_family or hits}, exact


def _best(names: dict[str, set[str]], words: set[str]) -> tuple[list[str], bool]:
    shared = {key: len(words & named) for key, named in names.items()}
    top = max(shared.values(), default=0)
    return [key for key, count in shared.items() if count == top > 0], top == len(words)


def forgotten_labels(ledger: Ledger, asked: str) -> list[str]:
    """Labels of the forgotten topics that the asked key or words touch."""
    family, subject = read_key(asked)
    words = search_words(subject or asked)
    names = {brand(subject), phrase(subject), *re.findall(r"[^\W_]+", subject.lower())}
    hashes = {subject_hash(ledger.user_id, name) for name in names if name}
    return sorted(
        {
            m.label
            for m in ledger.markers
            if (family in m.families and (not subject or m.subject_hash is None))
            or m.subject_hash in hashes
            or (words and words <= words_in(m.label))
        }
    )


# --- Wording


def noun(key: str) -> str:
    """The subject of a sentence about a fact: "your Netflix subscription"."""
    family, subject = split_key(key)
    words = subject.replace("_", " ").replace("emis", "EMIs")
    match family:
        case Family.SALARY_AMOUNT:
            return "your salary"
        case Family.RENT_AMOUNT:
            return "your rent"
        case Family.LOCATION_CITY:
            return "your city"
        case Family.HOME_LOAN_PAYER:
            return "the person who pays your home loan EMI"
        case Family.EMPLOYER | Family.SALARY_DAY:
            return f"your {family.value.replace('_', ' ')}"
        case Family.EMI_REMAINING:
            return f"the number of EMIs left on your {words.title()} loan"
        case Family.GOAL | Family.PLAN:
            return f"your {family.value} for {words}"
        case Family.EXPECTED_INCOME:
            return f"your expected {words}"
        case Family.PREFERENCE:
            return f"your preferred {words}"
        case Family.OTHER:
            return f"your {words}"
        case _:
            return f"your {key_noun(family, subject)}"


def value_text(record: MemoryRecord) -> str:
    family, _ = split_key(record.key)
    value = record.value
    if isinstance(value, str):
        if family is Family.HOME_LOAN_PAYER and value.startswith("self"):
            return value.replace("self", "you yourself", 1).replace("user pays", "you pay")
        return value
    if family is Family.SALARY_DAY:
        return f"the {_ordinal(int(value))} of the month"
    if family is Family.EMI_REMAINING:
        return f"{value:g}"
    if family is Family.OTHER and record.type is not FactType.INFERRED:
        return rupees(value * 100).replace("₹", "")
    return rupees(value * 100) + (" a month" if family in MONTHLY or record.type is FactType.INFERRED else "")


def _ordinal(n: int) -> str:
    ending = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{ending}"


def due_text(due: date) -> str:
    """A date on the first of a month usually means the user named only the month."""
    return f"{due:%B %Y}" if due.day == 1 else day_text(due)


def newest(records: Sequence[MemoryRecord], *statuses: Status) -> MemoryRecord | None:
    return next((r for r in reversed(records) if r.status in statuses), None)


def conflict_text(ledger: Ledger, records: Sequence[MemoryRecord]) -> str:
    """Both sides of a disagreement with their dates."""
    sides = [_side_text(ledger, r) for r in records if r.status is Status.CONFLICT]
    return f"There is a conflict about {noun(records[0].key)}: {', but '.join(sides)}."


def _side_text(ledger: Ledger, record: MemoryRecord) -> str:
    start = day_text(record.valid_from) if record.valid_from else None
    if record.type is FactType.OBSERVED:
        last = _last_payment(ledger, record)
        days = f" ({start} to {day_text(last)})" if start and last else ""
        if split_key(record.key)[0] is Family.CREDIT_CARD:
            return f"your bank data still shows payments{days}"
        return f"your bank data shows {value_text(record)}{days}"
    return f"you told me {value_text(record)}" + (f" (from {start})" if start else "")


def _last_payment(ledger: Ledger, record: MemoryRecord) -> date | None:
    return max((row.date for row in ledger.rows() if row.txn_id in record.source), default=None)


def fact_text(ledger: Ledger, records: Sequence[MemoryRecord], *, brief: bool = False) -> str:
    """What one key says now, then what is scheduled, then the value before. `brief` keeps only the first."""
    parts = []
    conflict = newest(records, Status.CONFLICT)
    current = newest(records, Status.CURRENT)
    ended = newest(records, Status.CANCELLED)
    scheduled = newest(records, Status.SCHEDULED)
    before = newest(records, Status.SUPERSEDED)
    subject = noun(records[0].key)
    if conflict:
        parts.append(conflict_text(ledger, records))
    elif current:
        parts.append(f"{subject} is {value_text(current)}{_due(current)}{'' if brief else _origin(current)}.")
    elif ended:
        since = f" since {day_text(ended.valid_from)}" if ended.valid_from else ""
        parts.append(f"{subject} is {value_text(ended)}{since}{'' if brief else _origin(ended)}.")
    if scheduled:
        start = f" from {day_text(scheduled.valid_from)}" if scheduled.valid_from and not scheduled.due else ""
        verb = "is scheduled to be" if not scheduled.due else "is scheduled:"
        parts.append(f"{subject} {verb} {value_text(scheduled)}{start}{_due(scheduled)}.")
    if before and not parts:
        until = f" until {day_text(before.valid_to)}" if before.valid_to else ""
        parts.append(f"{subject} was {value_text(before)}{until}. I have nothing newer.")
    elif before and not brief and not conflict and value_text(before) != (current and value_text(current)):
        until = f" until {day_text(before.valid_to)}" if before.valid_to else " before"
        parts.append(f"It was {value_text(before)}{until}.")
    return " ".join(part[0].upper() + part[1:] for part in parts)


def _due(record: MemoryRecord) -> str:
    return f", due {due_text(record.due)}" if record.due else ""


def _origin(record: MemoryRecord) -> str:
    if record.type is FactType.STATED:
        return ", as you told me"
    if record.type is FactType.INFERRED:
        ended = record.status is Status.CANCELLED
        return ", because no payment came when it was due" if ended else ", worked out from your other facts"
    return f", seen in your bank data since {day_text(record.valid_from)}" if record.valid_from else ""


# --- The query


def recall(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Says what is stored. One or two keys get their history; more get one short sentence each."""
    found = facts_for(ledger, call)
    facts = found.facts
    ranked = sorted(facts, key=lambda key: min(_ORDER.index(r.status) for r in facts[key]))
    lines: list[str] = []
    shown: list[str] = []
    for key in ranked:
        line = fact_text(ledger, facts[key], brief=len(ranked) > 2)
        if shown and sum(map(len, lines)) + len(line) > _MAX_LENGTH:
            break
        shown.append(key)
        lines.append(line)
    running = [r for key in ranked if (r := newest(facts[key], Status.CURRENT))]
    amounts = [r.value for r in running if not isinstance(r.value, str)]
    families = {split_key(key)[0] for key in ranked}
    values = [float(r.value) for key in shown for r in facts[key] if not isinstance(r.value, str)]
    if len(amounts) > 1 and len(families) == 1 and families <= MONTHLY:
        lines.append(f"The current ones come to {rupees(sum(amounts) * 100)} a month together.")
        values.append(float(sum(amounts)))
    if rest := ranked[len(shown) :]:
        more = listed([noun(key) for key in rest[:3]])
        lines.append(f"I also have {len(rest)} more, including {more}." if len(rest) > 3 else f"I also have {more}.")
    around = [found.nearest, *lines, found.left_out]
    return QueryResult(call.fn, tuple(line for line in around if line), tuple(values))
