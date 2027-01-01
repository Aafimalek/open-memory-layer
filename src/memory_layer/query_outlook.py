"""Looking ahead: what is left after a new cost, and how much to save for a goal. Facts only, no advice."""

from datetime import date

from memory_layer.models import Category, Family, QueryCall, Status
from memory_layer.naming import split_key
from memory_layer.query_base import (
    Ledger,
    Missing,
    QueryResult,
    Selection,
    balance_at,
    day_text,
    forgot_text,
    forgotten_in,
    listed,
    net_flow,
    over_months,
    total,
    window,
)
from memory_layer.query_facts import amount_of, current_salary, money, usual_months, versions_of
from memory_layer.query_recall import (
    due_text,
    facts_for,
    forgotten_labels,
    newest,
    noun,
)
from memory_layer.when import month_end, resolve_period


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
    if hidden := forgotten_in(ledger, Selection(), days):
        span += f", without your {listed(hidden)}, which you asked me to forget, so the real figure is different"
    return round(net_flow(ledger, days) / len(months)) / 100, span


def what_if(call: QueryCall, ledger: Ledger) -> QueryResult:
    """What is left in a typical month after `amount` more a month, and after a one-off cost.

    Rent needs care: the user may name the new rent instead of the extra, or pay it in cash.
    """
    typical = _left_each_month(ledger)
    if typical is None:
        raise Missing("I need one complete month of bank data to work out what you have left each month.")
    left, span = typical
    rent = versions_of(ledger, Family.RENT_AMOUNT)
    rent_now, rent_later = amount_of(newest(rent, Status.CURRENT)), newest(rent, Status.SCHEDULED)
    next_rent = amount_of(rent_later)
    extra, rent_text = abs(call.amount or 0.0), ""
    about_rent = bool(call.key and call.key.startswith("rent")) or call.category is Category.RENT
    notes: list[str] = []
    if rent_now and not total(ledger, Selection(category=Category.RENT), window(ledger, None))[1]:
        left -= rent_now
        notes.append(f"This takes off your rent of {money(rent_now)}, which is not in your bank data.")
        if extra == rent_now:
            extra = 0.0
    if rent_now and extra and (extra == next_rent or (about_rent and extra > rent_now)):
        rent_text, extra = f" for a rent of {money(extra)}", extra - rent_now
    basis = f"That is money in minus money out, averaged over {span}."
    if extra:
        lines = [
            f"With {money(extra)} more a month{rent_text}, {_left_text(left - extra)} in a typical month, "
            f"down from {money(left)}. {basis}"
        ]
        values = [left - extra, left, extra]
    else:
        lines = [f"In a typical month {_have_text(left)}. {basis}"]
        values = [left]
    lines += notes
    salary = current_salary(ledger)
    if extra and not rent_text and not about_rent and salary:
        text, shares = _emi_share(ledger, extra, salary)
        lines.append(text)
        values += shares
    if call.one_off:
        text, after = _one_off(ledger, abs(call.one_off), left - extra)
        lines.append(text)
        values += after
    if rent_later and rent_now and next_rent and rent_later.valid_from and extra != next_rent - rent_now:
        rise = next_rent - rent_now
        lines.append(
            f"Your rent is scheduled to be {money(next_rent)} from {day_text(rent_later.valid_from)}. "
            f"After that {_left_text(left - extra - rise)}."
        )
        values += [next_rent, left - extra - rise]
    return QueryResult(call.fn, tuple(lines), tuple(values))


def _have_text(left: float) -> str:
    return f"you have {money(left)} left" if left >= 0 else f"you are short by {money(-left)}"


def _left_text(left: float) -> str:
    return f"you would have {money(left)} left" if left >= 0 else f"you would be short by {money(-left)}"


def _emi_share(ledger: Ledger, extra: float, salary: float) -> tuple[str, list[float]]:
    keys = sorted({r.key for r in ledger.records if split_key(r.key)[0] is Family.EMI})
    emis = sum(amount_of(newest(versions_of(ledger, key), Status.CURRENT)) or 0 for key in keys)
    now, then = round(emis / salary * 100, 1), round((emis + extra) / salary * 100, 1)
    line = f"If that is an EMI, EMIs would take {then}% of your salary"
    line += f", up from {now}%." if emis else "."
    if forgotten := forgotten_labels(ledger, Family.EMI):
        line += f" That share leaves out your {listed(forgotten)}, which you asked me to forget."
    return line, [then, now]


def _one_off(ledger: Ledger, cost: float, left: float) -> tuple[str, list[float]]:
    found = balance_at(ledger, ledger.as_of)
    balance = found[0] / 100 if found else 0.0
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
    goals = _goals(ledger, call)
    lines: list[str] = []
    values: list[float] = []
    for name, amount, due in goals[:3]:
        if due is None:
            lines.append(f"I know {name} is {money(amount)}, but not by when, so I can't spread it over months.")
            continue
        months = (due.year - ledger.as_of.year) * 12 + due.month - ledger.as_of.month
        last = month_end(due) if due.day == 1 else due
        if last < ledger.as_of:
            lines.append(f"The date for {name} ({money(amount)}, {due_text(due)}) has passed.")
        elif months < 2:
            lines.append(f"You need the whole {money(amount)} at once, because {name} is due {due_text(due)}.")
            values.append(amount)
        else:
            each = round(amount / months, 2)
            lines.append(
                f"Save {money(each)} a month for {months} months to reach {money(amount)} by {due_text(due)}. "
                f"This is for {name}."
            )
            values += [each, amount]
    if values and (typical := _left_each_month(ledger)):
        lines.append(f"In a typical month {_have_text(typical[0])} (average of {typical[1]}).")
        values.append(typical[0])
    return QueryResult(call.fn, tuple(lines), tuple(values), ok=bool(values))


def _goals(ledger: Ledger, call: QueryCall) -> list[tuple[str, float, date | None]]:
    """Name, amount and due date of each goal meant. Falls back to the amount and period in the call."""
    try:
        keys = list(facts_for(ledger, call).facts) if call.key else sorted({r.key for r in ledger.records})
    except Missing:
        keys = []
    for family in (Family.GOAL, Family.PLAN):
        found = [
            (noun(key), amount, record.due)
            for key in keys
            if split_key(key)[0] is family
            and (record := newest(versions_of(ledger, key), Status.CONFLICT, Status.CURRENT))
            and (amount := amount_of(record)) is not None
        ]
        if found:
            return found
    if call.amount is None:
        raise Missing("I have no savings goal with an amount stored for you.")
    asked = resolve_period(call.period, ledger.as_of, ledger.as_of)
    return [("this goal", abs(call.amount), asked.start if asked.start > ledger.as_of else None)]
