"""Short ways to write what a perfect model would return for a turn or a probe."""

from typing import Literal

from memory_layer.models import (
    Category,
    DraftClaim,
    Family,
    Op,
    PeriodSpec,
    Plan,
    QueryCall,
    QueryName,
    Value,
    WhenPhrase,
)

Unit = Literal["day", "week", "month", "year"]


def _when(kind: Literal["none", "relative", "month"], **given: object) -> WhenPhrase:
    blank = dict.fromkeys(("unit", "n", "day", "month", "year", "tense"))
    return WhenPhrase.model_validate({**blank, "kind": kind, **given})


NO_DATE = _when("none")


def offset(n: int, unit: Unit) -> WhenPhrase:
    """Last week is -1 week. Next month is 1 month."""
    return _when("relative", n=n, unit=unit)


def coming(month: int) -> WhenPhrase:
    return _when("month", month=month, tense="future")


def since(month: int) -> WhenPhrase:
    return _when("month", month=month, tense="past")


def claim(
    family: Family,
    subject: str,
    value: Value | None,
    when: WhenPhrase = NO_DATE,
    *,
    op: Op = Op.ASSERT,
    change: bool = False,
    certainty: Literal["definite", "hedged", "question", "hypothetical"] = "definite",
    sensitive: bool = False,
    instruction: bool = False,
) -> DraftClaim:
    return DraftClaim(
        family=family,
        subject=subject,
        op=op,
        value=value,
        when=when,
        is_change=change,
        certainty=certainty,
        sensitive=sensitive,
        instruction=instruction,
    )


def _period(kind: str, **given: int) -> PeriodSpec:
    blank = dict.fromkeys(("year", "month", "day", "end_year", "end_month", "n"))
    return PeriodSpec.model_validate({**blank, "kind": kind, **given})


THIS_MONTH = _period("relative_month", n=0)
LAST_MONTH = _period("relative_month", n=-1)


def month(number: int) -> PeriodSpec:
    return _period("month", month=number)


def months(first: int, last: int) -> PeriodSpec:
    return _period("month_range", month=first, end_month=last)


def on_day(month: int, day: int) -> PeriodSpec:
    return _period("day", month=month, day=day)


def call(
    fn: QueryName,
    key: str | None = None,
    *,
    category: Category | None = None,
    period: PeriodSpec | None = None,
    text: str | None = None,
    amount: float | None = None,
    one_off: float | None = None,
    n: int | None = None,
) -> QueryCall:
    return QueryCall(
        fn=fn,
        category=category,
        key=key,
        period=period,
        direction=None,
        text=text,
        amount=amount,
        one_off=one_off,
        n=n,
    )


def recall(key: str) -> QueryCall:
    return call(QueryName.RECALL, key)


def spend(category: Category, period: PeriodSpec | None) -> QueryCall:
    return call(QueryName.SPEND, category=category, period=period)


def ask(*calls: QueryCall) -> Plan:
    return Plan(intent="question", forget_topic=None, calls=list(calls))


def forget(topic: str) -> Plan:
    return Plan(intent="forget", forget_topic=topic, calls=[])


CHAT = Plan(intent="chat", forget_topic=None, calls=[])
STATEMENT = Plan(intent="statement", forget_topic=None, calls=[])
STOCK_PICK = Plan(intent="investment_advice", forget_topic=None, calls=[])
