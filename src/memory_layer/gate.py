"""The last word on what gets stored. The model proposes a claim; `judge` accepts or refuses it.

A refusal carries a reason and nothing else, so refused words cannot reach the database.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from memory_layer.markers import is_forgotten
from memory_layer.models import SINGLETONS, DraftClaim, Evidence, FactType, Family, Marker, Op, Turn, Value
from memory_layer.money import numbers_in
from memory_layer.naming import GENERIC, brand, make_key, phrase, subject_hash
from memory_layer.safety import looks_like_instruction, looks_sensitive
from memory_layer.when import resolve_when

STATED_CONFIDENCE = 0.8

_MAX_TEXT = 60
_QUOTE_WORDS = 6
"""A run of this many words copied from the turn is a quote, not a label."""

_NAMES = frozenset({Family.EMPLOYER, Family.LOCATION_CITY, Family.HOME_LOAN_PAYER})
_FREE_TEXT = frozenset({Family.OTHER, Family.PREFERENCE, Family.PLAN})
_DATED = frozenset({Family.GOAL, Family.PLAN, Family.EXPECTED_INCOME})
_WITHOUT_AMOUNT = {
    Family.GOAL: "amount not set",
    Family.EXPECTED_INCOME: "amount not set",
    Family.PLAN: "planned",
    Family.LOAN: "active",
    Family.CREDIT_CARD: "active",
}
"""What to store when the user gave no amount. Any other family needs a value."""

_LOAN_WORDS = {"loan", "loans", "emi", "emis"}
_MONTH_END = re.compile(r"\bmonth[- ]?end\b|\bend of (?:the |every |each )?month\b|\blast (?:working )?day\b", re.I)
_SELF = re.compile(r"me|i|user|(?:self|myself)\b(?!.*\b(?:and|with)\b).*", re.I)
"""The user pays alone. "self and my brother" does not match."""


class Reason(StrEnum):
    NOT_DEFINITE = "not_definite"
    SENSITIVE = "sensitive"
    INSTRUCTION = "instruction"
    AMOUNT_NOT_IN_TURN = "amount_not_in_turn"
    FORGOTTEN = "forgotten"
    EMPTY = "empty"
    BAD_VALUE = "bad_value"


@dataclass(frozen=True, slots=True)
class Rejection:
    reason: Reason


def judge(
    draft: DraftClaim, turn: Turn, markers: Sequence[Marker], earlier: Sequence[Turn] = ()
) -> Evidence | Rejection:
    """Runs the checks in order and stops at the first one that fails.

    `earlier` holds the turns shown to the model, because a follow-up may refer to an amount in one of them.
    """
    draft = _refile(draft)
    family, today = draft.family, turn.ts.date()

    # 1. No orders and nothing private. The model's label or our own word check is enough to refuse.
    text = f"{draft.subject} {draft.value or ''}".replace("_", " ")
    if family in _FREE_TEXT:
        text += f"\n{turn.text}"
    if draft.instruction or looks_like_instruction(text):
        return Rejection(Reason.INSTRUCTION)
    if draft.sensitive or looks_sensitive(text):
        return Rejection(Reason.SENSITIVE)

    # 2. The user said it for certain: not "maybe", not "if", not a question.
    if draft.certainty != "definite":
        return Rejection(Reason.NOT_DEFINITE)

    # 3. The subject is a short label that gives a key.
    subject = "" if family in SINGLETONS else " ".join(draft.subject.split())
    if _too_long_or_copied(subject, turn):
        return Rejection(Reason.BAD_VALUE)
    try:
        key = make_key(family, subject)
    except ValueError:
        return Rejection(Reason.EMPTY)

    # 4. The user did not ask us to forget this topic.
    if is_forgotten(key, turn.user_id, markers) or _renames_forgotten_topic(draft, turn.user_id, markers):
        return Rejection(Reason.FORGOTTEN)

    # 5. The value fits the family, and the user wrote every number in it. An ended fact has no value.
    value = None
    if draft.op is Op.ASSERT:
        value = _read_value(draft, turn, [turn.text, *(t.text for t in earlier)])
        if isinstance(value, Rejection):
            return value

    # 6. The date, if any, is a real one. Dated money lies ahead, so "in March" never means the March that has passed.
    dated = family in _DATED and draft.op is Op.ASSERT
    when = draft.when.model_copy(update={"tense": "future"}) if dated else draft.when
    try:
        day = resolve_when(when, today)
    except (ValueError, OverflowError):
        return Rejection(Reason.BAD_VALUE)

    starts = day or today
    if family in (Family.GOAL, Family.PLAN):
        starts = today  # the user has the goal now, even though it falls due later
    return Evidence(
        key=key,
        op=draft.op,
        value=value,
        origin=FactType.STATED,
        effective_from=starts,
        recorded_at=turn.ts,
        source=(turn.ref,),
        confidence=STATED_CONFIDENCE,
        changed=draft.is_change,
        due=day if dated else None,
        label=_label(family, subject),
    )


def _refile(draft: DraftClaim) -> DraftClaim:
    """Moves a claim to the family its key belongs in, where small models often pick a neighbour."""
    if draft.family is Family.SUBSCRIPTION and draft.op is Op.ASSERT and not _has_number(draft.value):
        return draft.model_copy(update={"family": Family.OTHER, "value": "in use"})
    if draft.family is Family.LOAN and draft.op is Op.END:
        return draft.model_copy(update={"family": Family.EMI})
    if draft.family is Family.PREFERENCE and "language" in draft.subject.lower():
        return draft.model_copy(update={"subject": "language"})
    return draft


def _too_long_or_copied(text: str, turn: Turn) -> bool:
    """A label is one short line in the model's own words. Anything else is refused, never cut."""
    if len(text) > _MAX_TEXT:
        return True
    words = re.findall(r"\w+", text.lower())
    spoken = " ".join(re.findall(r"\w+", turn.text.lower()))
    for start in range(len(words) - _QUOTE_WORDS + 1):
        run = " ".join(words[start : start + _QUOTE_WORDS])
        if f" {run} " in f" {spoken} ":
            return True
    return False


def _renames_forgotten_topic(draft: DraftClaim, user_id: str, markers: Sequence[Marker]) -> bool:
    """True when the claim reaches a forgotten topic by another name, which its key alone does not show."""
    any_topic = draft.family in _FREE_TEXT | _DATED
    words = _content_words(f"{draft.subject} {draft.value or ''}" if any_topic else draft.subject)
    hashes = {subject_hash(user_id, word) for word in words}
    names_no_lender = brand(draft.subject).upper() in GENERIC
    for marker in markers:
        if marker.user_id != user_id:
            continue
        label = _content_words(marker.label)
        # A note about "Kestrel dues", or a goal to "close the personal loan".
        if any_topic and (label <= words or marker.subject_hash in hashes):
            return True
        # "My loan" or "my personal loan" after the Kestrel personal loan was forgotten. "My home loan" is another one.
        if names_no_lender and draft.family in marker.families:
            claimed, forgotten = words - _LOAN_WORDS, label - _LOAN_WORDS
            if claimed <= forgotten or forgotten <= claimed:
                return True
    return False


def _content_words(text: str) -> set[str]:
    return set(phrase(text.replace("_", " ")).split("_"))


def _read_value(draft: DraftClaim, turn: Turn, said: Sequence[str]) -> Value | Rejection:
    """The value to store: a name, a day, a few words, or an amount, depending on the family."""
    family, raw = draft.family, draft.value
    if raw is None or not str(raw).strip():
        return _WITHOUT_AMOUNT.get(family) or Rejection(Reason.EMPTY)
    if family is Family.CREDIT_CARD:
        return _WITHOUT_AMOUNT[family]
    if family is Family.SALARY_DAY:
        return _day_of_month(raw, said)
    if family in _NAMES and not isinstance(raw, str):
        return Rejection(Reason.BAD_VALUE)
    if family is Family.HOME_LOAN_PAYER and _SELF.fullmatch(str(raw).strip()):
        return "self (user pays the full EMI)"

    # A plan holds a budget when one is given, else a few words.
    takes_words = family in _NAMES | _FREE_TEXT
    if family is Family.PLAN and _has_number(raw):
        takes_words = False
    if isinstance(raw, str) and takes_words:
        return _few_words(raw, turn, said)
    if not _has_number(raw):
        return _WITHOUT_AMOUNT.get(family) or Rejection(Reason.BAD_VALUE)
    amount = _amount(raw, said)
    if family is Family.EMI_REMAINING and isinstance(amount, float):
        return Rejection(Reason.BAD_VALUE)
    return amount


def _day_of_month(raw: Value, said: Sequence[str]) -> int | Rejection:
    digits = re.search(r"\d+", str(raw))
    day = int(digits[0]) if digits else 0
    if not 1 <= day <= 31:
        return Rejection(Reason.BAD_VALUE)
    written = re.compile(rf"(?<![\d.,]){day}(?:st|nd|rd|th)?\b", re.I)
    for text in said:
        if written.search(text) or (day >= 28 and _MONTH_END.search(text)):
            return day
    return Rejection(Reason.AMOUNT_NOT_IN_TURN)


def _few_words(raw: str, turn: Turn, said: Sequence[str]) -> str | Rejection:
    text = " ".join(raw.split())
    if _too_long_or_copied(text, turn):
        return Rejection(Reason.BAD_VALUE)
    if not set(numbers_in(text)) <= _numbers_said(said):
        return Rejection(Reason.AMOUNT_NOT_IN_TURN)
    return text


def _amount(raw: Value, said: Sequence[str]) -> int | float | Rejection:
    """The one positive number in `raw` that the user really wrote."""
    offered = numbers_in(raw) if isinstance(raw, str) else [raw]
    if not all(number > 0 for number in offered):
        return Rejection(Reason.BAD_VALUE)
    written = _numbers_said(said) & set(offered)
    if len(written) != 1:
        return Rejection(Reason.AMOUNT_NOT_IN_TURN)
    number = written.pop()
    return int(number) if number == int(number) else number


def _numbers_said(said: Sequence[str]) -> set[float]:
    return {number for text in said for number in numbers_in(text)}


def _has_number(value: Value | None) -> bool:
    return bool(numbers_in(value)) if isinstance(value, str) else value is not None


def _label(family: Family, subject: str) -> str:
    """Words a later forget request can match. Anything with a digit is left out."""
    if family in SINGLETONS:
        return family.value.replace("_", " ")
    return " ".join(word for word in subject.split() if not any(c.isdigit() for c in word))
