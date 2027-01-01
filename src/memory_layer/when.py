"""Date phrases to dates. Models name the phrase; only this file does calendar work."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Literal

from memory_layer.models import PeriodSpec, WhenPhrase


def month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def add_months(day: date, n: int) -> date:
    """Moves by whole months and clamps the day, so 31 January plus one is 28 February."""
    index = day.year * 12 + day.month - 1 + n
    year, month = index // 12, index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def resolve_when(when: WhenPhrase, said_on: date) -> date | None:
    """The day the phrase points at, or None when the user gave no date.

    A phrase about a month resolves to its first day.
    """
    if when.kind == "none":
        return None
    if when.kind == "relative":
        n = when.n or 0
        if when.unit == "day":
            return said_on + timedelta(days=n)
        if when.unit == "week":
            return said_on + timedelta(weeks=n)
        months = n * 12 if when.unit == "year" else n
        return add_months(said_on.replace(day=1), months)
    if when.month is None:
        return None
    last_day = calendar.monthrange(when.year or 2000, when.month)[1]
    day = min(max(when.day or 1, 1), last_day)
    if when.year is not None:
        meant = date(when.year, when.month, day)
        # "From January", said in December, with this year filled in by the model.
        contradicts = when.tense == "future" and month_end(meant) < said_on
        if not contradicts:
            return meant
    return _nearest_year(when.month, day, said_on, when.tense)


def _nearest_year(month: int, day: int, said_on: date, tense: Literal["past", "future"] | None) -> date:
    """The closest matching month on the side the user meant, or on either side when nobody said.

    The current month fits both sides.
    """
    options = [
        date(year, month, min(day, calendar.monthrange(year, month)[1]))
        for year in range(said_on.year - 1, said_on.year + 2)
    ]
    if tense == "future":
        options = [d for d in options if month_end(d) >= said_on]
    elif tense == "past":
        options = [d for d in options if d.replace(day=1) <= said_on]
    return min(options, key=lambda d: abs((d - said_on).days))


@dataclass(frozen=True, slots=True)
class Period:
    """Both ends included. `cut_short` means the period runs past the day we are allowed to see."""

    start: date
    end: date
    cut_short: bool = False

    def months(self) -> list[date]:
        """The first day of every month the period touches."""
        first = self.start.replace(day=1)
        count = (self.end.year - first.year) * 12 + self.end.month - first.month + 1
        return [add_months(first, i) for i in range(count)]


def resolve_period(spec: PeriodSpec | None, as_of: date, first_day: date) -> Period:
    """Turns a spec into dates and never looks past `as_of`. `first_day` is the oldest bank row."""
    start, end = _bounds(spec, as_of, first_day)
    if start > as_of:
        return Period(start, end, cut_short=True)
    return Period(start, min(end, as_of), cut_short=end > as_of)


def _bounds(spec: PeriodSpec | None, as_of: date, first_day: date) -> tuple[date, date]:
    this_month = as_of.replace(day=1)
    if spec is None or spec.kind == "all":
        return first_day, as_of
    if spec.kind == "relative_month":
        start = add_months(this_month, spec.n or 0)
        return start, month_end(start)
    if spec.kind == "last_n_months":
        return add_months(this_month, -(spec.n or 1)), this_month - timedelta(days=1)
    if spec.month is None:
        return first_day, as_of
    start = _spec_month(spec.year, spec.month, as_of)
    if spec.kind == "day" and spec.day:
        day = start.replace(day=min(spec.day, month_end(start).day))
        return day, day
    if spec.kind == "month_range" and spec.end_month:
        end = _spec_month(spec.end_year, spec.end_month, as_of)
        return (start, month_end(end)) if start <= end else (end, month_end(start))
    return start, month_end(start)


def _spec_month(year: int | None, month: int, as_of: date) -> date:
    if year is None:
        return _nearest_year(month, 1, as_of, "past")
    return date(year, month, 1)
