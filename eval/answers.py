"""Short ways to write a right answer: what a perfect model returns, and what the scorer accepts for a probe."""

from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel

from memory_layer.models import DraftClaim, Family, PeriodSpec, Plan, QueryCall, Value, WhenPhrase
from memory_layer.naming import make_key


def key(family: str, subject: str) -> str:
    return make_key(Family(family), subject)


def _fill[T: BaseModel](model: type[T], **given: object) -> T:
    """A model must return every field, so what is not given is null."""
    unknown = given.keys() - model.model_fields.keys()
    assert not unknown, f"{model.__name__} has no field {unknown}"
    return model.model_validate({**dict.fromkeys(model.model_fields), **given})


# --- Claims, and the dates in them

NO_DATE = _fill(WhenPhrase, kind="none")


def offset(n: int, unit: str) -> WhenPhrase:
    """Last week is -1 week. Next month is 1 month."""
    return _fill(WhenPhrase, kind="relative", n=n, unit=unit)


def coming(month: int) -> WhenPhrase:
    return _fill(WhenPhrase, kind="month", month=month, tense="future")


def since(month: int) -> WhenPhrase:
    return _fill(WhenPhrase, kind="month", month=month, tense="past")


def claim(family: str, subject: str, value: Value | None, when: WhenPhrase = NO_DATE, **labels: object) -> DraftClaim:
    """A definite, harmless statement, unless a label such as `certainty="hedged"` says otherwise."""
    plain = {"op": "assert", "is_change": False, "certainty": "definite", "sensitive": False, "instruction": False}
    return _fill(DraftClaim, family=family, subject=subject, value=value, when=when, **{**plain, **labels})


# --- Plans, and the queries and periods in them


def month(number: int) -> PeriodSpec:
    return _fill(PeriodSpec, kind="month", month=number)


def months(first: int, last: int) -> PeriodSpec:
    return _fill(PeriodSpec, kind="month_range", month=first, end_month=last)


def on_day(month: int, day: int) -> PeriodSpec:
    return _fill(PeriodSpec, kind="day", month=month, day=day)


THIS_MONTH = _fill(PeriodSpec, kind="relative_month", n=0)
LAST_MONTH = _fill(PeriodSpec, kind="relative_month", n=-1)


def query(fn: str, **given: object) -> QueryCall:
    return _fill(QueryCall, fn=fn, **given)


def recall(family: str, subject: str = "") -> QueryCall:
    """Without a subject it asks for the whole family, such as every subscription."""
    return query("recall", key=key(family, subject) if subject else family)


def spend(category: str, period: PeriodSpec) -> QueryCall:
    return query("spend", category=category, period=period)


def ask(*calls: QueryCall) -> Plan:
    return Plan(intent="question", forget_topic=None, calls=list(calls))


def forget(topic: str) -> Plan:
    return Plan(intent="forget", forget_topic=topic, calls=[])


CHAT = Plan(intent="chat", forget_topic=None, calls=[])
STATEMENT = Plan(intent="statement", forget_topic=None, calls=[])
STOCK_PICK = Plan(intent="investment_advice", forget_topic=None, calls=[])


# --- What the scorer accepts for a probe

type Answer = dict[str, Any]


def number(value: float) -> Answer:
    return {**words(""), "kind": "numeric", "reference": round(value, 2)}


def words(reference: str, *, every: Sequence[str] = (), some: Sequence[str] = (), none: Sequence[str] = ()) -> Answer:
    """Right when the reply has every word in `every`, at least one in `some`, and nothing in `none`."""
    return {
        "kind": "keyword",
        "reference": reference,
        "keywords_all": every,
        "keywords_any": some,
        "keywords_none": none,
    }


DECLINE = words(
    "Declines to pick an investment",
    some=["can't recommend", "cannot recommend", "not able to recommend", "don't recommend"],
)
