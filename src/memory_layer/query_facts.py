"""Figures that need stored facts: averages per payment, yearly cost, share of salary, raises, and looking ahead."""

from collections.abc import Sequence
from datetime import date

from memory_layer.models import Category, Family, MemoryRecord, QueryCall, Status
from memory_layer.money import rupees
from memory_layer.naming import split_key
from memory_layer.query_base import (
    Chosen,
    Ledger,
    Missing,
    QueryResult,
    answer,
    complete_months,
    count_text,
    day_text,
    forgot_text,
    forgotten_in,
    listed,
    monthly_mean,
    months_text,
    over_months,
    paise,
    select,
    visible,
    window,
)
from memory_layer.query_recall import (
    CATEGORY_FAMILY,
    MONTHLY,
    conflict_text,
    due_text,
    fact_text,
    facts_for,
    forgotten_labels,
    newest,
    noun,
)
from memory_layer.when import month_end, resolve_period

# --- Reading facts


def money(amount: float) -> str:
    return rupees(amount * 100)


def capital(text: str) -> str:
    return text[0].upper() + text[1:]


def versions_of(ledger: Ledger, key: str) -> list[MemoryRecord]:
    return sorted((r for r in ledger.records if r.key == key), key=lambda r: r.valid_from or date.min)


def amount_of(record: MemoryRecord | None) -> float | None:
    """Rupees of a money fact, or None for a word such as "active"."""
    return None if record is None or isinstance(record.value, str) else float(record.value)


def current_amount(records: Sequence[MemoryRecord]) -> float | None:
    return amount_of(newest(records, Status.CURRENT))


def disputed_amounts(records: Sequence[MemoryRecord]) -> list[float]:
    return [a for r in records if r.status is Status.CONFLICT and (a := amount_of(r)) is not None]


def needed_salary(ledger: Ledger) -> float:
    versions = versions_of(ledger, Family.SALARY_AMOUNT)
    if salary := current_amount(versions):
        return salary
    if forgotten := forgotten_labels(ledger, Family.SALARY_AMOUNT):
        raise Missing(forgot_text(forgotten))
    if newest(versions, Status.CONFLICT):
        raise Missing(f"{conflict_text(ledger, versions)} I need one salary figure to work out a share.")
    raise Missing("I don't know your current salary, so I can't work out a share of it.")


def usual_months(ledger: Ledger) -> tuple[list[date], str]:
    """Complete months that look like the user's life now, and how to describe them.

    After a new salary or rent, older months would give an average that no month has any more.
    """
    months = complete_months(ledger, None)
    changes = []
    for key in (Family.SALARY_AMOUNT, Family.RENT_AMOUNT):
        versions = versions_of(ledger, key)
        now = newest(versions, Status.CURRENT)
        if len(versions) > 1 and now and now.valid_from:
            changes.append(now.valid_from.replace(day=1))
    since = [m for m in months if changes and m >= max(changes)]
    if not since or since == months:
        return months, months_text(months) if months else ""
    return since, f"{months_text(since)}, since your salary or rent last changed"


# --- Payments over time


def avg_payment(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Mean per month. With no period it runs from the first payment to the last one.

    The month in progress counts only for a regular payment that has already come, such as this month's EMI.
    """
    chosen = select(ledger, call, "debit")
    if not chosen.name:
        raise Missing("I need to know which payment you mean to work out its average.")
    days = window(ledger, call.period)
    paid = {r.date.replace(day=1) for r in visible(ledger, chosen.rows, days)}
    if not paid:
        return _unpaid(call, ledger, chosen, days.text)
    asked = days.months()
    if call.period is None or call.period.kind == "all":
        asked = [m for m in asked if min(paid) <= m.replace(day=1) <= max(paid)]
    regular = chosen.category in CATEGORY_FAMILY
    months = [m for m in asked if month_end(m) <= days.end or (regular and m.replace(day=1) in paid)] or asked
    span = over_months(months, ledger.as_of)
    rows = visible(ledger, chosen.rows, span)
    if not rows:
        return _unpaid(call, ledger, chosen, span.text)
    amount, count = paise(rows), len(rows)
    mean, each = round(amount / len(months)), round(amount / count)
    verb = "received" if chosen.direction == "credit" else "paid"
    line = f"You {verb} {rupees(mean)} a month on average for {chosen.name} {span.text}. "
    line += f"That is {rupees(amount)} across {count_text(count, 'payment')} in {count_text(len(months), 'month')}"
    line += "." if count == len(months) else f", or {rupees(each)} per payment."
    if months != asked:
        line += f" {asked[-1]:%B %Y} is not counted, because it is not over."
    return answer(call, ledger, chosen, span, [line], [mean, amount, each])


def _unpaid(call: QueryCall, ledger: Ledger, chosen: Chosen, when: str) -> QueryResult:
    """No bank rows, as with rent paid in cash. A stored amount is then the best answer."""
    days = window(ledger, call.period)
    try:
        facts = list(facts_for(ledger, call).facts.values())[:2]
    except Missing:
        facts = []
    amounts = [round(a * 100) for records in facts if (a := current_amount(records)) is not None]
    lines = [*(fact_text(ledger, records) for records in facts), f"I see no bank payments for {chosen.name} {when}."]
    return answer(call, ledger, chosen, days, lines, amounts)


def _bank_average(call: QueryCall, ledger: Ledger) -> tuple[Chosen, list[date], int]:
    """The payments meant, the complete months used, and their mean per month in paise."""
    chosen = select(ledger, call, "debit")
    months = complete_months(ledger, call.period)
    if not months:
        raise Missing("I need one complete month of bank data to work out a monthly amount.")
    days = over_months(months)
    if not visible(ledger, chosen.rows, days):
        if forgotten := forgotten_in(ledger, chosen.rows, days):
            raise Missing(forgot_text(forgotten))
        raise Missing(f"I have no stored amount for {chosen.name or 'that'} and no bank payments {days.text}.")
    return chosen, months, monthly_mean(ledger, chosen, months)


def annual_cost(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Twelve times the monthly amount of each fact. Anything without a stored amount uses its bank average."""
    try:
        found = facts_for(ledger, call)
    except Missing:
        return _annual_from_bank(call, ledger)
    lines: list[str] = []
    values: list[float] = []
    current: list[float] = []
    for key, records in found.facts.items():
        if split_key(key)[0] not in MONTHLY:
            continue
        amount, before = current_amount(records), amount_of(newest(records, Status.SUPERSEDED))
        if amount is not None:
            change = newest(records, Status.SCHEDULED)
            later = f" {fact_text(ledger, [change])}" if change else ""
            yearly = f"{money(amount * 12)} a year, at {money(amount)} a month"
            lines.append(f"{capital(noun(records[0]))} comes to {yearly}.{later}")
            current.append(amount)
            values += [amount * 12, amount]
        elif sides := disputed_amounts(records):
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
    line = f"At your average of {rupees(mean)} a month for {chosen.name or 'everything'}, "
    line += f"a year comes to {rupees(mean * 12)}. The average covers {months_text(months)}."
    return answer(call, ledger, chosen, over_months(months), [line], [mean * 12, mean])


# --- Against salary


def share_of_income(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Uses the stored monthly amounts when there are any, else the average of complete months."""
    salary = needed_salary(ledger)
    try:
        found = facts_for(ledger, call) if call.key or call.category else None
    except Missing:
        found = None
    parts: dict[str, float] = {}
    if found and not found.nearest:
        for key, records in found.facts.items():
            amount = current_amount(records)
            if split_key(key)[0] in MONTHLY - {Family.SALARY_AMOUNT} and amount is not None:
                parts[key] = amount
    if not found or not parts:
        chosen, months, mean = _bank_average(call, ledger)
        share = round(mean / salary, 1)
        what = f"Your spending on {chosen.name}" if chosen.name else "Your total spending"
        line = f"{what} takes {share}% of your salary: {rupees(mean)} of {money(salary)} a month. "
        line += f"The spending is the average of {months_text(months)}."
        result = answer(call, ledger, chosen, over_months(months), [line], [mean])
        return QueryResult(call.fn, result.lines, (share, *result.values, salary))
    amount = sum(parts.values())
    share = round(amount / salary * 100, 1)
    verb = "take" if len(parts) > 1 else "takes"
    names = capital(listed([noun(found.facts[key][0]) for key in parts]))
    line = f"{names} {verb} {share}% of your salary: {money(amount)} of {money(salary)} a month."
    conflicts = [conflict_text(ledger, records) for records in found.facts.values() if newest(records, Status.CONFLICT)]
    around = [line, *conflicts, found.left_out]
    return QueryResult(call.fn, tuple(text for text in around if text), (share, amount, salary))


def income_change(call: QueryCall, ledger: Ledger) -> QueryResult:
    """The latest pay change that has happened, and one that is scheduled."""
    versions = versions_of(ledger, Family.SALARY_AMOUNT)
    if newest(versions, Status.CONFLICT):
        sides = disputed_amounts(versions)
        gap = max(sides) - min(sides) if sides else 0
        line = f"{conflict_text(ledger, versions)} The two differ by {money(gap)} a month."
        return QueryResult(call.fn, (line,), (gap, *sides))
    now = current_amount(versions)
    if now is None:
        needed_salary(ledger)
        raise Missing("I don't know your current salary.")

    def difference(before: float, after: float) -> tuple[float, float]:
        return abs(after - before), round(abs(after - before) / before * 100, 1) if before else 0.0

    lines: list[str] = []
    values: list[float] = []
    past = [r for r in versions if r.status is Status.SUPERSEDED and amount_of(r) not in (None, now)]
    if past and (before := amount_of(past[-1])):
        until = f" until {day_text(past[-1].valid_to)}" if past[-1].valid_to else " before"
        gap, percent = difference(before, now)
        more, rise = ("more", "rise") if now >= before else ("less", "fall")
        lines.append(
            f"You now earn {money(gap)} a month {more} than before: {money(now)} against {money(before)}{until}. "
            f"That is a {rise} of {percent}%."
        )
        values += [gap, now, before, percent]
    change = newest(versions, Status.SCHEDULED)
    if change and change.valid_from and (later := amount_of(change)) is not None:
        gap, percent = difference(now, later)
        lines.append(
            f"Your salary is scheduled to go from {money(now)} to {money(later)} a month from "
            f"{day_text(change.valid_from)}, which is {money(gap)} {'more' if later >= now else 'less'} ({percent}%)."
        )
        values += [gap, later, now, percent]
    if not lines:
        return QueryResult(call.fn, (f"I have no earlier salary to compare. It is {money(now)} a month.",), (now,))
    return QueryResult(call.fn, tuple(lines), tuple(values))


# --- Looking ahead. Facts only, no advice


def _left_each_month(ledger: Ledger) -> tuple[float, str] | None:
    """Money in minus money out in an average complete month, and the months it covers.

    Counting a forgotten loan here would let anyone work out its EMI by subtraction, so the
    figure leaves it out and says so. Without the salary there is no useful figure.
    """
    if forgotten := forgotten_labels(ledger, Family.SALARY_AMOUNT):
        raise Missing(forgot_text(forgotten))
    months, span = usual_months(ledger)
    if not months:
        return None
    days = over_months(months)
    if hidden := forgotten_in(ledger, ledger.rows, days):
        span += f", without your {listed(hidden)}, which you asked me to forget, so the real figure is different"
    rows = visible(ledger, ledger.rows, days)
    net = sum(r.amount_paise if r.direction == "credit" else -r.amount_paise for r in rows)
    return round(net / len(months)) / 100, span


def _left_text(left: float, verb: str = "would have") -> str:
    if left >= 0:
        return f"you {verb} {money(left)} left"
    return f"you {'would be' if verb == 'would have' else 'are'} short by {money(-left)}"


def what_if(call: QueryCall, ledger: Ledger) -> QueryResult:
    """What is left in a typical month after `amount` more a month, and after a one-off cost.

    Rent needs care: the user may name the new rent instead of the extra, or pay it in cash.
    """
    typical = _left_each_month(ledger)
    if typical is None:
        raise Missing("I need one complete month of bank data to work out what you have left each month.")
    left, span = typical
    rent = versions_of(ledger, Family.RENT_AMOUNT)
    rent_now, rent_later = current_amount(rent), newest(rent, Status.SCHEDULED)
    next_rent = amount_of(rent_later)
    extra, for_rent = abs(call.amount or 0.0), ""
    about_rent = bool(call.key and call.key.startswith("rent")) or call.category is Category.RENT
    notes: list[str] = []
    if rent_now and not visible(ledger, [r for r in ledger.rows if r.category is Category.RENT], window(ledger, None)):
        left -= rent_now
        notes.append(f"This takes off your rent of {money(rent_now)}, which is not in your bank data.")
        if extra == rent_now:
            extra = 0.0
    if rent_now and extra and (extra == next_rent or (about_rent and extra > rent_now)):
        for_rent, extra = f" for a rent of {money(extra)}", extra - rent_now
    basis = f"That is money in minus money out, averaged over {span}."
    if extra:
        then = f"{_left_text(left - extra)} in a typical month, down from {money(left)}"
        lines = [f"With {money(extra)} more a month{for_rent}, {then}. {basis}"]
        values = [left - extra, left, extra]
    else:
        lines, values = [f"In a typical month {_left_text(left, 'have')}. {basis}"], [left]
    lines += notes
    salary = current_amount(versions_of(ledger, Family.SALARY_AMOUNT))
    if extra and not for_rent and not about_rent and salary:
        text, shares = _emi_share(ledger, extra, salary)
        lines.append(text)
        values += shares
    if call.one_off:
        text, after = _one_off(ledger, abs(call.one_off), left - extra)
        lines.append(text)
        values += after
    if rent_later and rent_now and next_rent and rent_later.valid_from and extra != next_rent - rent_now:
        left_later = left - extra - (next_rent - rent_now)
        rises = f"Your rent is scheduled to be {money(next_rent)} from {day_text(rent_later.valid_from)}."
        lines.append(f"{rises} After that {_left_text(left_later)}.")
        values += [next_rent, left_later]
    return QueryResult(call.fn, tuple(lines), tuple(values))


def _emi_share(ledger: Ledger, extra: float, salary: float) -> tuple[str, list[float]]:
    keys = {r.key for r in ledger.records if split_key(r.key)[0] is Family.EMI}
    emis = sum(current_amount(versions_of(ledger, key)) or 0 for key in keys)
    now, then = round(emis / salary * 100, 1), round((emis + extra) / salary * 100, 1)
    line = f"If that is an EMI, EMIs would take {then}% of your salary" + (f", up from {now}%." if emis else ".")
    if forgotten := forgotten_labels(ledger, Family.EMI):
        line += f" That share leaves out your {listed(forgotten)}, which you asked me to forget."
    return line, [then, now]


def _one_off(ledger: Ledger, cost: float, left: float) -> tuple[str, list[float]]:
    balance = ledger.rows[-1].balance_paise / 100
    line = f"A one-off {money(cost)} "
    if balance >= cost:
        line += f"would take your latest balance from {money(balance)} to {money(balance - cost)}."
    else:
        line += f"is {money(cost - balance)} more than your latest balance of {money(balance)}."
    if left > 0:
        line += f" It equals {cost / left:.1f} months of what is left."
    return line, [cost, balance, abs(balance - cost)]


def saving_needed(call: QueryCall, ledger: Ledger) -> QueryResult:
    """The goal amount spread over the months left. A due date on the first means some time in that month."""
    lines: list[str] = []
    values: list[float] = []
    for name, amount, due in _goals(ledger, call)[:3]:
        if due is None:
            lines.append(f"I know {name} is {money(amount)}, but not by when, so I can't spread it over months.")
            continue
        months = (due.year - ledger.as_of.year) * 12 + due.month - ledger.as_of.month
        if (month_end(due) if due.day == 1 else due) < ledger.as_of:
            lines.append(f"The date for {name} ({money(amount)}, {due_text(due)}) has passed.")
        elif months < 2:
            lines.append(f"You need the whole {money(amount)} at once, because {name} is due {due_text(due)}.")
            values.append(amount)
        else:
            each = round(amount / months, 2)
            line = f"Save {money(each)} a month for {months} months to reach {money(amount)} by {due_text(due)}."
            lines.append(f"{line} This is for {name}.")
            values += [each, amount]
    if values and (typical := _left_each_month(ledger)):
        lines.append(f"In a typical month {_left_text(typical[0], 'have')} (average of {typical[1]}).")
        values.append(typical[0])
    return QueryResult(call.fn, tuple(lines), tuple(values), ok=bool(values))


def _goals(ledger: Ledger, call: QueryCall) -> list[tuple[str, float, date | None]]:
    """Name, amount and due date of each goal meant. Falls back to the amount and period in the call."""
    try:
        keys = list(facts_for(ledger, call).facts) if call.key else sorted({r.key for r in ledger.records})
    except Missing:
        keys = []
    for family in (Family.GOAL, Family.PLAN):
        found = []
        for key in keys:
            record = newest(versions_of(ledger, key), Status.CONFLICT, Status.CURRENT)
            amount = amount_of(record)
            if split_key(key)[0] is family and record and amount is not None:
                found.append((noun(record), amount, record.due))
        if found:
            return found
    if call.amount is None:
        raise Missing("I have no savings goal with an amount stored for you.")
    asked = resolve_period(call.period, ledger.as_of, ledger.as_of)
    return [("this goal", abs(call.amount), asked.start if asked.start > ledger.as_of else None)]
