"""The last word on what gets stored. The model proposes a claim; this file accepts or refuses it.

A refusal carries a reason and nothing else, so refused words cannot reach the database.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from memory_layer.markers import is_forgotten
from memory_layer.models import SINGLETONS, DraftClaim, Evidence, FactType, Family, Marker, Op, Turn, Value, WhenPhrase
from memory_layer.money import numbers_in
from memory_layer.naming import GENERIC, brand, make_key, phrase, subject_hash
from memory_layer.safety import looks_like_instruction, looks_sensitive
from memory_layer.when import resolve_when

STATED_CONFIDENCE = 0.8
SELF_PAYS = "self (user pays the full EMI)"
IN_USE = "in use"

_MAX_TEXT = 60
_QUOTE_WORDS = 6
"""A run of this many words copied from the turn is a quote, not a label."""

_NAMES = frozenset({Family.EMPLOYER, Family.LOCATION_CITY, Family.HOME_LOAN_PAYER})
_FREE_TEXT = frozenset({Family.OTHER, Family.PREFERENCE, Family.PLAN})
_DATED = frozenset({Family.GOAL, Family.PLAN, Family.EXPECTED_INCOME})
_HOLDS_NOW = frozenset({Family.GOAL, Family.PLAN})
"""The user has the goal today, even though it falls due later. Expected income starts on its day."""
_WITHOUT_AMOUNT = {
    Family.GOAL: "amount not set",
    Family.EXPECTED_INCOME: "amount not set",
    Family.PLAN: "planned",
    Family.LOAN: "active",
    Family.CREDIT_CARD: "active",
}
_SELF = re.compile(r"me|i|user|(?:self|myself)\b(?!.*\b(?:and|with)\b).*", re.I)
_LOAN_WORDS = {"loan", "loans", "emi", "emis"}
_MONTH_END = re.compile(r"\bmonth[- ]?end\b|\bend of (?:the |every |each )?month\b|\blast (?:working )?day\b", re.I)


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


class _Refused(Exception):
    def __init__(self, reason: Reason) -> None:
        self.reason = reason


def judge(
    draft: DraftClaim, turn: Turn, markers: Sequence[Marker], earlier: Sequence[Turn] = ()
) -> Evidence | Rejection:
    """`earlier` holds the turns shown to the model, because a follow-up may refer to an amount in one of them."""
    try:
        return _accept(_refile(draft), turn, markers, [turn.text, *(t.text for t in earlier)])
    except _Refused as refused:
        return Rejection(refused.reason)


def _accept(draft: DraftClaim, turn: Turn, markers: Sequence[Marker], said: Sequence[str]) -> Evidence:
    _check_labels(draft, turn)
    subject = "" if draft.family in SINGLETONS else _short(draft.subject, turn)
    try:
        key = make_key(draft.family, subject)
    except ValueError:
        raise _Refused(Reason.EMPTY) from None
    if _on_forgotten_topic(draft, key, turn.user_id, markers):
        raise _Refused(Reason.FORGOTTEN)
    value = None if draft.op is Op.END else _value(draft, turn, said)
    dated = draft.family in _DATED and draft.op is Op.ASSERT
    day = _day_meant(draft.when, turn.ts.date(), ahead=dated)
    return Evidence(
        key=key,
        op=draft.op,
        value=value,
        origin=FactType.STATED,
        effective_from=turn.ts.date() if day is None or draft.family in _HOLDS_NOW else day,
        recorded_at=turn.ts,
        source=(turn.ref,),
        confidence=STATED_CONFIDENCE,
        changed=draft.is_change,
        due=day if dated else None,
        label=_label(draft.family, subject),
    )


def _refile(draft: DraftClaim) -> DraftClaim:
    """Moves a claim to the family its key belongs in, where small models often pick a neighbour."""
    if draft.family is Family.SUBSCRIPTION and draft.op is Op.ASSERT and not _has_number(draft.value):
        return draft.model_copy(update={"family": Family.OTHER, "value": IN_USE})
    if draft.family is Family.LOAN and draft.op is Op.END:
        return draft.model_copy(update={"family": Family.EMI})
    if draft.family is Family.PREFERENCE and "language" in draft.subject.lower():
        return draft.model_copy(update={"subject": "language"})
    return draft


def _check_labels(draft: DraftClaim, turn: Turn) -> None:
    """Either the model's label or the word check is enough to refuse."""
    text = f"{draft.subject} {draft.value or ''}".replace("_", " ")
    if draft.family in _FREE_TEXT:
        text += f"\n{turn.text}"
    if draft.instruction or looks_like_instruction(text):
        raise _Refused(Reason.INSTRUCTION)
    if draft.sensitive or looks_sensitive(text):
        raise _Refused(Reason.SENSITIVE)
    if draft.certainty != "definite":
        raise _Refused(Reason.NOT_DEFINITE)


def _on_forgotten_topic(draft: DraftClaim, key: str, user_id: str, markers: Sequence[Marker]) -> bool:
    """True when a marker covers the key, or the claim reaches the same topic by another name.

    "My personal loan" names no lender, and a note filed under `other` has its own key. Both
    would otherwise bring a forgotten loan back.
    """
    if is_forgotten(key, user_id, markers):
        return True
    roams = draft.family in _FREE_TEXT | _DATED
    words = _word_set(f"{draft.subject} {draft.value or ''}" if roams else draft.subject)
    unnamed = brand(draft.subject).upper() in GENERIC
    for marker in markers:
        if marker.user_id != user_id:
            continue
        label = _word_set(marker.label)
        if roams and (label <= words or marker.subject_hash in {subject_hash(user_id, w) for w in words}):
            return True
        kind, asked = words - _LOAN_WORDS, label - _LOAN_WORDS
        if draft.family in marker.families and unnamed and (asked <= kind or kind <= asked):
            return True
    return False


def _word_set(text: str) -> set[str]:
    return set(phrase(text.replace("_", " ")).split("_"))


def _value(draft: DraftClaim, turn: Turn, said: Sequence[str]) -> Value:
    family, raw = draft.family, draft.value
    if raw is None or not str(raw).strip():
        if family not in _WITHOUT_AMOUNT:
            raise _Refused(Reason.EMPTY)
        return _WITHOUT_AMOUNT[family]
    if family is Family.CREDIT_CARD:
        return _WITHOUT_AMOUNT[family]
    if family is Family.SALARY_DAY:
        return _day_of_month(raw, said)
    if family in _NAMES:
        if not isinstance(raw, str):
            raise _Refused(Reason.BAD_VALUE)
        if family is Family.HOME_LOAN_PAYER and _SELF.fullmatch(raw.strip()):
            return SELF_PAYS
        return _text(raw, turn, said)
    wordy = isinstance(raw, str) and not numbers_in(raw)
    if isinstance(raw, str) and (family in (Family.OTHER, Family.PREFERENCE) or (wordy and family is Family.PLAN)):
        return _text(raw, turn, said)
    if wordy:
        if family not in _WITHOUT_AMOUNT:
            raise _Refused(Reason.BAD_VALUE)
        return _WITHOUT_AMOUNT[family]
    number = _amount(raw, said)
    if family is Family.EMI_REMAINING and not isinstance(number, int):
        raise _Refused(Reason.BAD_VALUE)
    return number


def _amount(raw: Value, said: Sequence[str]) -> int | float:
    """The one positive number in `raw` that the user really wrote."""
    offered = numbers_in(raw) if isinstance(raw, str) else [raw]
    if not all(n > 0 for n in offered):
        raise _Refused(Reason.BAD_VALUE)
    spoken = _numbers_said(said)
    found = {n for n in offered if n in spoken}
    if len(found) != 1:
        raise _Refused(Reason.AMOUNT_NOT_IN_TURN)
    number = found.pop()
    return int(number) if number == int(number) else number


def _day_of_month(raw: Value, said: Sequence[str]) -> int:
    digits = re.search(r"\d+", str(raw))
    day = int(digits[0]) if digits else 0
    if not 1 <= day <= 31:
        raise _Refused(Reason.BAD_VALUE)
    written = re.compile(rf"(?<![\d.,]){day}(?:st|nd|rd|th)?\b", re.I)
    if not any(written.search(text) or (day >= 28 and _MONTH_END.search(text)) for text in said):
        raise _Refused(Reason.AMOUNT_NOT_IN_TURN)
    return day


def _text(raw: str, turn: Turn, said: Sequence[str]) -> str:
    text = _short(raw, turn)
    if not set(numbers_in(text)) <= _numbers_said(said):
        raise _Refused(Reason.AMOUNT_NOT_IN_TURN)
    return text


def _short(raw: str, turn: Turn) -> str:
    """One short line in the model's own words. A long or copied text is refused, never cut."""
    text = " ".join(raw.split())
    words, turn_words = _plain_words(text), _plain_words(turn.text)
    runs = (words[i : i + _QUOTE_WORDS] for i in range(len(words) - _QUOTE_WORDS + 1))
    if len(text) > _MAX_TEXT or any(f" {' '.join(run)} " in f" {' '.join(turn_words)} " for run in runs):
        raise _Refused(Reason.BAD_VALUE)
    return text


def _plain_words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def _numbers_said(said: Sequence[str]) -> set[float]:
    return {n for text in said for n in numbers_in(text)}


def _has_number(value: Value | None) -> bool:
    return bool(numbers_in(value)) if isinstance(value, str) else value is not None


def _day_meant(when: WhenPhrase, said_on: date, *, ahead: bool) -> date | None:
    """A goal, plan, or income is always ahead, so "in March" can never mean the March that has passed."""
    try:
        return resolve_when(when.model_copy(update={"tense": "future"}) if ahead else when, said_on)
    except (ValueError, OverflowError):
        raise _Refused(Reason.BAD_VALUE) from None


def _label(family: Family, subject: str) -> str:
    """Words a later forget request can match. Anything with a digit is left out."""
    if family in SINGLETONS:
        return family.value.replace("_", " ")
    return " ".join(word for word in subject.split() if not any(c.isdigit() for c in word))
