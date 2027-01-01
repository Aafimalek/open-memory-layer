"""Turns evidence into versioned facts. Pure: same evidence, markers, and day, same records.

R1  Agreement adds a source to the version it agrees with, and no record.
R2  A new amount in the bank closes the old version the day before it starts.
R3  A claim about a later day is scheduled. What holds now stays open.
R4  The user ended it and payments stopped: the bank version closes, a cancelled record opens.
R5  The user ended it and a payment came more than a week later: conflict.
R6  The user describes now and the bank shows something else: conflict.
R7  The user announced a change: it holds unless a payment on or after that day shows otherwise.
R8  The bank shows nothing: the user's latest word is the fact.

To trace one key, such as a card the user closed while payments go on:
1. `_versions` takes the key's evidence, oldest first, and builds the records at the end.
2. `KeyState.add` files each item under what the bank shows, what the user says now, or what is planned.
3. `_bank_disagrees` decides whether the last payment came late enough to contradict the user.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from memory_layer.markers import covers
from memory_layer.models import Evidence, FactType, Family, Marker, MemoryRecord, Op, Status, Value
from memory_layer.naming import split_key

MONEY_LEFT = f"{Family.OTHER}:money_left_after_emis"
MONEY_LEFT_INPUTS = frozenset({Family.SALARY_AMOUNT, Family.RENT_AMOUNT, Family.EMI})
END_GRACE = timedelta(days=7)
AGREEMENT_BONUS = 0.02
MAX_CONFIDENCE = 0.99
CONFLICT_CONFIDENCE = 0.5
AMOUNT_TOLERANCE = 0.02
_CLOSED_NOT_CANCELLED = frozenset({Family.CREDIT_CARD, Family.EMI, Family.EMI_REMAINING, Family.LOAN})


def project(evidence: list[Evidence], markers: list[Marker], as_of: datetime) -> list[MemoryRecord]:
    """Every version of every fact one user's evidence supports at `as_of`, minus forgotten topics."""
    by_key: defaultdict[str, list[Evidence]] = defaultdict(list)
    for item in evidence:
        if item.recorded_at <= as_of and not any(covers(m, item.key) for m in markers):
            by_key[item.key].append(item)
    records: list[MemoryRecord] = []
    for items in by_key.values():
        records += _versions(items, as_of.date())
    records += _money_left(records, markers)
    return sorted(records, key=lambda r: (r.key, r.valid_from or date.min, r.status, str(r.value)))


def _versions(items: list[Evidence], today: date) -> list[MemoryRecord]:
    """Replays one key in date order, then compares the bank with the user once."""
    state = KeyState()
    for item in sorted(items, key=_replay_order):
        state.start_plan_if_due(_day(item))
        state.add(item)
    state.start_plan_if_due(today)

    bank, claim = state.bank, state.claim
    live: list[MemoryRecord] = []
    if bank and claim and _bank_disagrees(claim, bank):  # R5, R6, R7
        live = [_record(bank, Status.CONFLICT), _record(claim, Status.CONFLICT)]
    elif claim:  # R4, R7, R8
        state.close(bank, claim)
        live = [_record(claim, Status.CANCELLED if claim.op is Op.END else Status.CURRENT)]
    elif bank:
        live = [_record(bank, Status.CURRENT)]
    if state.plan:  # R3
        live.append(_record(state.plan, Status.SCHEDULED))
    return state.past + live


@dataclass
class KeyState:
    """One key partway through its replay."""

    bank: Evidence | None = None
    """The latest run of equal payments."""
    claim: Evidence | None = None
    """The user's word about now. None when the bank already says the same."""
    plan: Evidence | None = None
    """The user's word about a later day."""
    past: list[MemoryRecord] = field(default_factory=list)

    def add(self, item: Evidence) -> None:
        stated = item.origin is FactType.STATED
        if stated and _is_ahead(item):  # R3, and a claim about a later day is a change however it was worded
            self.plan = self.replace(self.plan, item.model_copy(update={"changed": True}))

        elif stated:
            if item.op is Op.END:  # a planned change cannot happen any more
                self.close(self.plan, item)
                self.plan = None
            self.believe(item)

        elif item.op is Op.END:  # payments stopped without a word: only a guess, so an end the user stated wins
            if not any(word and word.op is Op.END for word in (self.claim, self.plan)):
                self.believe(item)

        else:  # R2: a run of equal payments starts
            self.close(self.bank, item)
            self.bank = item
            if self.claim and _same_value(self.claim, item):  # R1: the bank now shows what the user said
                self.bank = _support(item, self.claim)
                self.claim = None
            if self.plan and _same_value(self.plan, item):  # the change came early
                self.believe(self.plan)
                self.plan = None

    def start_plan_if_due(self, day: date) -> None:
        if self.plan and self.plan.effective_from <= day:
            self.believe(self.plan)
            self.plan = None

    def believe(self, claim: Evidence) -> None:
        """`claim` becomes the word about now, or only a source when the bank already says the same."""
        if self.bank and _same_value(claim, self.bank):  # R1, which also settles an earlier disagreement
            self.bank = _support(self.bank, claim)
            self.close(self.claim, claim)
            self.claim = None
        else:
            self.claim = self.replace(self.claim, claim)

    def replace(self, old: Evidence | None, new: Evidence) -> Evidence:
        """What stands once `new` is said after `old`: `old` with one more source, or `new`."""
        if old and _repeats(old, new, self.bank):  # R1
            return new if old.origin is FactType.INFERRED else _support(old, new)
        self.close(old, new)
        return new

    def close(self, old: Evidence | None, by: Evidence) -> None:
        """An end closes `old` on its own day. A new value closes it the day before."""
        if old:
            last_day = by.effective_from if by.op is Op.END else by.effective_from - timedelta(days=1)
            # A plan replaced before it began would otherwise end before it starts.
            self.past.append(_record(old, Status.SUPERSEDED, max(last_day, old.effective_from)))


def _bank_disagrees(claim: Evidence, bank: Evidence) -> bool:
    """For a claim that differs from the bank: is the latest payment late enough to count against it?"""
    last_paid = bank.last_seen or bank.effective_from
    if claim.op is Op.END:
        return last_paid > claim.effective_from + END_GRACE  # R5, else R4
    if claim.changed:
        return last_paid >= claim.effective_from  # R7
    return True  # R6


def _repeats(old: Evidence, new: Evidence, bank: Evidence | None) -> bool:
    """True when `new` only says `old` again."""
    if not _same_value(old, new) or new.due not in (None, old.due):
        return False
    is_change = new.changed or new.op is Op.END
    if not is_change or new.effective_from == old.effective_from:
        return True
    # The same change with a new date is news if it is still ahead (it was moved), or if the bank
    # proved the first date wrong (the user closed the card again, this time for real).
    proved_wrong = bank is not None and _bank_disagrees(old, bank)
    return not _is_ahead(new) and not proved_wrong


def _same_value(a: Evidence, b: Evidence) -> bool:
    """Amounts may differ by 2%. Text matches when one side holds every word of the other."""
    if a.op is not b.op:
        return False
    x, y = _value(a), _value(b)
    if isinstance(x, str) or isinstance(y, str):
        x_words, y_words = _words(x), _words(y)
        return x_words <= y_words or y_words <= x_words
    return abs(x - y) <= AMOUNT_TOLERANCE * max(abs(x), abs(y))


def _words(value: Value) -> set[str]:
    return set(re.findall(r"[^\W_]+", str(value).lower()))


def _value(item: Evidence) -> Value:
    if item.op is Op.END:
        return "closed" if split_key(item.key)[0] in _CLOSED_NOT_CANCELLED else "cancelled"
    if item.value is None:
        raise ValueError(f"{item.key} from {item.source} asserts no value")
    return item.value


def _is_ahead(claim: Evidence) -> bool:
    return claim.effective_from > claim.recorded_at.date()


def _day(item: Evidence) -> date:
    """Claims count from when they were said, bank evidence from when it starts."""
    return item.recorded_at.date() if item.origin is FactType.STATED else item.effective_from


def _replay_order(item: Evidence) -> tuple[date, bool, datetime, tuple[str, ...]]:
    """Oldest first. On the same day the bank goes before the user."""
    return (_day(item), item.origin is FactType.STATED, item.recorded_at, item.source)


def _support(version: Evidence, by: Evidence) -> Evidence:
    """R1: the same version, with one more source and a little more confidence."""
    return version.model_copy(
        update={
            "source": tuple(dict.fromkeys(version.source + by.source)),
            "confidence": min(MAX_CONFIDENCE, round(version.confidence + AGREEMENT_BONUS, 2)),
        }
    )


def _record(item: Evidence, status: Status, valid_to: date | None = None) -> MemoryRecord:
    return MemoryRecord(
        key=item.key,
        value=_value(item),
        type=item.origin,
        status=status,
        valid_from=item.effective_from,
        valid_to=valid_to,
        source=item.source,
        confidence=CONFLICT_CONFIDENCE if status is Status.CONFLICT else item.confidence,
        due=item.due,
        label=item.label,
    )


def _money_left(records: list[MemoryRecord], markers: list[Marker]) -> list[MemoryRecord]:
    """Salary less rent and EMIs, or nothing when an input is missing, disputed, or forgotten.

    A figure that left out a forgotten EMI would be wrong, and one that kept it would give it away.
    """
    if any(MONEY_LEFT_INPUTS & set(m.families) for m in markers):
        return []
    inputs = [r for r in records if split_key(r.key)[0] in MONEY_LEFT_INPUTS]
    if any(r.status is Status.CONFLICT for r in inputs):
        return []
    current = [r for r in inputs if r.status is Status.CURRENT]
    amounts = {r.key: r.value for r in current if isinstance(r.value, int | float)}
    salary = amounts.pop(Family.SALARY_AMOUNT, None)
    if salary is None or not any(split_key(key)[0] is Family.EMI for key in amounts):
        return []
    return [
        MemoryRecord(
            key=MONEY_LEFT,
            value=round(salary - sum(amounts.values()), 2),
            type=FactType.INFERRED,
            status=Status.CURRENT,
            valid_from=max(r.valid_from for r in current if r.valid_from),
            valid_to=None,
            source=tuple(dict.fromkeys(ref for r in current for ref in r.source)),
            confidence=0.6,
            derived_from=tuple(sorted([Family.SALARY_AMOUNT.value, *amounts])),
        )
    ]
