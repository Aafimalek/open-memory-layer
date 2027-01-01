"""Figures that need stored facts: average payments, yearly cost, share of salary, and pay changes."""

from dataclasses import replace
from datetime import date

from memory_layer.models import Family, MemoryRecord, QueryCall, Status
from memory_layer.money import rupees
from memory_layer.naming import split_key
from memory_layer.query_base import (
    Ledger,
    Missing,
    QueryResult,
    Selection,
    Window,
    answer_from,
    complete_months,
    count_text,
    day_text,
    fetch,
    forgot_text,
    forgotten_in,
    listed,
    monthly_mean,
    months_text,
    over_months,
    total,
    window,
)
from memory_layer.query_match import select
from memory_layer.query_recall import (
    CATEGORY_FAMILY,
    MONTHLY,
    conflict_text,
    fact_text,
    facts_for,
    forgotten_labels,
    newest,
    noun,
)
from memory_layer.when import month_end


def amount_of(record: MemoryRecord | None) -> float | None:
    """Rupees of a money fact, or None for a word such as "active"."""
    return None if record is None or isinstance(record.value, str) else float(record.value)


def money(amount: float) -> str:
    return rupees(amount * 100)


def versions_of(ledger: Ledger, key: str) -> list[MemoryRecord]:
    return sorted((r for r in ledger.records if r.key == key), key=lambda r: r.valid_from or date.min)


def current_salary(ledger: Ledger) -> float | None:
    return amount_of(newest(versions_of(ledger, Family.SALARY_AMOUNT), Status.CURRENT))


def usual_months(ledger: Ledger) -> tuple[list[date], str]:
    """Complete months that look like the user's life now, and how to describe them.

    After a new salary or rent, older months would give an average that no month has any more.
    """
    months = complete_months(ledger, None)
    changes = [
        now.valid_from
        for key in (Family.SALARY_AMOUNT, Family.RENT_AMOUNT)
        if len(versions := versions_of(ledger, key)) > 1
        and (now := newest(versions, Status.CURRENT))
        and now.valid_from
    ]
    since = [m for m in months if changes and m >= max(changes).replace(day=1)]
    if not since or since == months:
        return months, months_text(months) if months else ""
    return since, f"{months_text(since)}, since your salary or rent last changed"


def _needed_salary(ledger: Ledger) -> float:
    salary = current_salary(ledger)
    if salary:
        return salary
    if forgotten := forgotten_labels(ledger, Family.SALARY_AMOUNT):
        raise Missing(forgot_text(forgotten))
    versions = versions_of(ledger, Family.SALARY_AMOUNT)
    if newest(versions, Status.CONFLICT):
        raise Missing(f"{conflict_text(ledger, versions)} I need one salary figure to work out a share.")
    raise Missing("I don't know your current salary, so I can't work out a share of it.")


# --- Payments over time


def avg_payment(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Mean per month. With no period it runs from the first payment to the last one.

    The month in progress counts only for a regular payment that has already come, such as this month's EMI.
    """
    chosen = select(ledger, call)
    if chosen == Selection(direction=call.direction):
        raise Missing("I need to know which payment you mean to work out its average.")
    chosen = replace(chosen, direction=chosen.direction or "debit")
    days = window(ledger, call.period)
    paid = {str(month) for (month,) in fetch(ledger, chosen, days, "DISTINCT substr(date, 1, 7)")}
    if not paid:
        return _unpaid(call, ledger, chosen, days)
    regular = chosen.category in CATEGORY_FAMILY
    asked = days.months()
    if call.period is None or call.period.kind == "all":
        asked = [m for m in asked if min(paid) <= f"{m:%Y-%m}" <= max(paid)]
    months = [m for m in asked if month_end(m) <= days.end or (regular and f"{m:%Y-%m}" in paid)] or asked
    span = over_months(months, ledger.as_of)
    amount, count = total(ledger, chosen, span)
    if not count:
        return _unpaid(call, ledger, chosen, span)
    mean, each = round(amount / len(months)), round(amount / count)
    verb = "received" if chosen.direction == "credit" else "paid"
    line = f"You {verb} {rupees(mean)} a month on average for {chosen.name} {span.text}. "
    line += f"That is {rupees(amount)} across {count_text(count, 'payment')} in {count_text(len(months), 'month')}"
    line += "." if count == len(months) else f", or {rupees(each)} per payment."
    if months != asked:
        line += f" {asked[-1]:%B %Y} is not counted, because it is not over."
    return answer_from(call, ledger, chosen, span, [line], [mean, amount, each])


def _unpaid(call: QueryCall, ledger: Ledger, chosen: Selection, days: Window) -> QueryResult:
    """No bank rows, as with rent paid in cash. A stored amount is then the best answer."""
    line = f"I see no bank payments for {chosen.name} {days.text}."
    try:
        facts = list(facts_for(ledger, call).facts.values())[:2]
    except Missing:
        facts = []
    amounts = [a for records in facts if (a := amount_of(newest(records, Status.CURRENT))) is not None]
    lines = [*(fact_text(ledger, records) for records in facts), line]
    return answer_from(call, ledger, chosen, days, lines, [round(a * 100) for a in amounts])


def annual_cost(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Twelve times the monthly amount of each fact. Anything without a stored amount uses its bank average."""
    try:
        found = facts_for(ledger, call)
    except Missing:
        return _annual_from_bank(call, ledger)
    facts = {key: records for key, records in found.facts.items() if split_key(key)[0] in MONTHLY}
    lines: list[str] = []
    values: list[float] = []
    current: list[float] = []
    for key, records in facts.items():
        amount = amount_of(newest(records, Status.CURRENT))
        if amount is not None:
            current.append(amount)
            values += [amount * 12, amount]
            change = newest(records, Status.SCHEDULED)
            later = f" {fact_text(ledger, [change])}" if change else ""
            lines.append(
                f"{_start(noun(key))} comes to {money(amount * 12)} a year, at {money(amount)} a month.{later}"
            )
            continue
        sides = [a for r in records if r.status is Status.CONFLICT and (a := amount_of(r)) is not None]
        before = amount_of(newest(records, Status.SUPERSEDED))
        if sides:
            yearly = " or ".join(money(a * 12) for a in sides)
            lines.append(f"{conflict_text(ledger, records)} That is {yearly} a year.")
            values += [x for a in sides for x in (a * 12, a)]
        elif before is not None:
            cost = f"At {money(before)} a month it came to {money(before * 12)} a year."
            lines.append(f"{fact_text(ledger, records, brief=True)} {cost}")
            values += [before * 12, before]
    if not lines:
        return _annual_from_bank(call, ledger)
    if len(current) > 1:
        together = sum(current)
        yearly = f"{money(together * 12)} a year, at {money(together)} a month"
        lines.insert(0, f"Your {len(current)} current payments come to {yearly}.")
        values = [together * 12, together, *values]
    around = [found.nearest, *lines, found.left_out]
    return QueryResult(call.fn, tuple(line for line in around if line), tuple(values))


def _annual_from_bank(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen, months, mean = _bank_average(call, ledger)
    line = (
        f"At your average of {rupees(mean)} a month for {chosen.name or 'everything'}, "
        f"a year comes to {rupees(mean * 12)}. The average covers {months_text(months)}."
    )
    return answer_from(call, ledger, chosen, over_months(months), [line], [mean * 12, mean])


def _bank_average(call: QueryCall, ledger: Ledger) -> tuple[Selection, list[date], int]:
    """The rows meant, the complete months used, and their mean per month in paise."""
    chosen = select(ledger, call)
    chosen = replace(chosen, direction=chosen.direction or "debit")
    months = complete_months(ledger, call.period)
    if not months:
        raise Missing("I need one complete month of bank data to work out a monthly amount.")
    days = over_months(months)
    if not total(ledger, chosen, days)[1]:
        forgotten = forgotten_in(ledger, chosen, days)
        nothing = f"I have no stored amount for {chosen.name or 'that'} and no bank payments {days.text}."
        raise Missing(forgot_text(forgotten) if forgotten else nothing)
    return chosen, months, monthly_mean(ledger, chosen, months)


def _start(text: str) -> str:
    return text[0].upper() + text[1:]


# --- Against salary


def share_of_income(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Uses the stored monthly amounts when there are any, else the average of complete months."""
    salary = _needed_salary(ledger)
    try:
        found = facts_for(ledger, call) if call.key or call.category else None
    except Missing:
        found = None
    parts = {
        key: amount
        for key, records in (found.facts if found and not found.nearest else {}).items()
        if split_key(key)[0] in MONTHLY - {Family.SALARY_AMOUNT}
        and (amount := amount_of(newest(records, Status.CURRENT))) is not None
    }
    if not found or not parts:
        return _share_from_bank(call, ledger, salary)
    amount = sum(parts.values())
    share = round(amount / salary * 100, 1)
    names = listed([noun(key) for key in parts])
    verb = "take" if len(parts) > 1 else "takes"
    line = f"{_start(names)} {verb} {share}% of your salary: {money(amount)} of {money(salary)} a month."
    conflicts = [conflict_text(ledger, records) for records in found.facts.values() if newest(records, Status.CONFLICT)]
    around = [line, *conflicts, found.left_out]
    return QueryResult(call.fn, tuple(text for text in around if text), (share, amount, salary))


def _share_from_bank(call: QueryCall, ledger: Ledger, salary: float) -> QueryResult:
    chosen, months, mean = _bank_average(call, ledger)
    share = round(mean / salary, 1)
    what = f"Your spending on {chosen.name}" if chosen.name else "Your total spending"
    line = f"{what} takes {share}% of your salary: {rupees(mean)} of {money(salary)} a month. "
    line += f"The spending is the average of {months_text(months)}."
    result = answer_from(call, ledger, chosen, over_months(months), [line], [mean])
    return replace(result, values=(share, *result.values, salary))


def income_change(call: QueryCall, ledger: Ledger) -> QueryResult:
    """The latest pay change that has happened, and one that is scheduled."""
    versions = versions_of(ledger, Family.SALARY_AMOUNT)
    conflict, now = newest(versions, Status.CONFLICT), current_salary(ledger)
    if conflict:
        sides = [a for r in versions if r.status is Status.CONFLICT and (a := amount_of(r)) is not None]
        gap = max(sides) - min(sides) if sides else 0
        line = f"{conflict_text(ledger, versions)} The two differ by {money(gap)} a month."
        return QueryResult(call.fn, (line,), (gap, *sides))
    if now is None:
        _needed_salary(ledger)
        raise Missing("I don't know your current salary.")
    lines: list[str] = []
    values: list[float] = []
    past = [r for r in versions if r.status is Status.SUPERSEDED and amount_of(r) not in (None, now)]
    if past and (before := amount_of(past[-1])):
        until = f" until {day_text(past[-1].valid_to)}" if past[-1].valid_to else " before"
        gap, percent, more, rise = _difference(before, now)
        lines.append(
            f"You now earn {money(gap)} a month {more} than before: {money(now)} against {money(before)}{until}. "
            f"That is a {rise} of {percent}%."
        )
        values += [gap, now, before, percent]
    change = newest(versions, Status.SCHEDULED)
    if change and change.valid_from and (later := amount_of(change)) is not None:
        gap, percent, more, _ = _difference(now, later)
        lines.append(
            f"Your salary is scheduled to go from {money(now)} to {money(later)} a month from "
            f"{day_text(change.valid_from)}, which is {money(gap)} {more} ({percent}%)."
        )
        values += [gap, later, now, percent]
    if not lines:
        return QueryResult(call.fn, (f"I have no earlier salary to compare. It is {money(now)} a month.",), (now,))
    return QueryResult(call.fn, tuple(lines), tuple(values))


def _difference(before: float, after: float) -> tuple[float, float, str, str]:
    gap = after - before
    percent = round(abs(gap) / before * 100, 1) if before else 0.0
    return abs(gap), percent, "more" if gap >= 0 else "less", "rise" if gap >= 0 else "fall"
