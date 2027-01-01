"""The fixed set of questions the planner can ask. Every figure the assistant gives comes from here.

This file answers from bank rows. `query_facts` answers from stored facts.
"""

from collections import Counter
from dataclasses import replace

from memory_layer.models import Category, QueryCall, QueryName
from memory_layer.money import rupees
from memory_layer.query_base import (
    Chosen,
    Ledger,
    Missing,
    QueryResult,
    answer,
    category_words,
    complete_months,
    count_text,
    day_text,
    forgotten_in,
    listed,
    monthly_mean,
    months_text,
    over_months,
    paise,
    payment_text,
    select,
    visible,
    window,
)
from memory_layer.query_facts import (
    annual_cost,
    avg_payment,
    income_change,
    saving_needed,
    share_of_income,
    usual_months,
    what_if,
)
from memory_layer.query_recall import recall
from memory_layer.when import month_end

MAX_ROWS = 5
NOT_LIVING_COSTS = (Category.EMI, Category.INVESTMENT, Category.CARD_PAYMENT)


def run(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Answers one planned call. A question without an answer gives `ok=False` and a line that says why."""
    try:
        return _FUNCTIONS[call.fn](call, ledger)
    except Missing as missing:
        return QueryResult(call.fn, (str(missing),), (), ok=False)


def _verb_and_object(chosen: Chosen, *, habit: bool = False) -> tuple[str, str]:
    """Such as ("spent", " on food"), or ("receive", " as salary") for a habit."""
    if chosen.direction == "credit":
        verb, link = ("receive" if habit else "received"), "as" if chosen.category is Category.SALARY else "in"
    else:
        verb, link = ("spend" if habit else "spent"), "on"
    if chosen.name:
        return verb, f" {link} {chosen.name}"
    return verb, "" if habit else " in total"


def _scope(chosen: Chosen) -> str:
    """Reads after "transactions": " for food"."""
    if chosen.by_text:
        return chosen.name.removeprefix("payments")
    return f" for {chosen.name}" if chosen.name else ""


def spend(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Total and count. Search text may name money in or out, so that goes to the transaction search."""
    chosen = select(ledger, call, "debit")
    if chosen.by_text:
        return find_transactions(call.model_copy(update={"direction": None, "amount": None}), ledger)
    days = window(ledger, call.period)
    rows = visible(ledger, chosen.rows, days)
    verb, what = _verb_and_object(chosen)
    if not rows:
        line = f"You {verb} ₹0{what} {days.text}. There are no such transactions."
        return answer(call, ledger, chosen, days, [line], [0])
    lines = [f"You {verb} {rupees(paise(rows))}{what} {days.text}, across {count_text(len(rows), 'transaction')}."]
    amounts = [paise(rows)]
    months = days.complete_months()
    if len(months) > 1:
        mean = monthly_mean(ledger, chosen, months)
        lines.append(f"The average over complete months, {months_text(months)}, is {rupees(mean)} a month.")
        amounts.append(mean)
    return answer(call, ledger, chosen, days, lines, amounts)


def typical_month(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = select(ledger, call, "debit")
    months = complete_months(ledger, call.period)
    if not months:
        so_far = spend(call.model_copy(update={"period": None}), ledger)
        return replace(so_far, lines=("You have no complete month of bank data yet.", *so_far.lines))
    days = over_months(months)
    mean = monthly_mean(ledger, chosen, months)
    verb, what = _verb_and_object(chosen, habit=True)
    span = f"{count_text(len(months), 'complete month')}, {months_text(months)}"
    lines = [f"You {verb} {rupees(mean)}{what} in a typical month. This is the average of {span}."]
    amounts = [mean]
    everything_out = not chosen.name and chosen.direction == "debit"
    if everything_out and not forgotten_in(ledger, ledger.rows, days):
        money_in = [r for r in visible(ledger, ledger.rows, days) if r.direction == "credit"]
        left = round(paise(money_in) / len(months)) - mean
        lines.append(f"Money in minus money out is {rupees(left)} a month over the same months.")
        amounts.append(left)
    return answer(call, ledger, chosen, days, lines, amounts)


def top_categories(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Ranks every outflow, then living costs alone. With no period it ranks the average month."""
    typical = call.period is None or call.period.kind == "all"
    months, span = usual_months(ledger) if typical else ([], "")
    days = over_months(months) if months else window(ledger, call.period)
    chosen = Chosen([r for r in ledger.rows if r.direction == "debit"], direction="debit")
    totals: Counter[Category] = Counter()
    for row in visible(ledger, chosen.rows, days):
        totals[row.category or Category.OTHER] += row.amount_paise
    if not totals:
        return answer(call, ledger, chosen, days, [f"You have no payments out {days.text}."], [])
    biggest_first = sorted(totals.items(), key=lambda item: (-item[1], item[0]))
    ranked = [(category, round(amount / (len(months) or 1))) for category, amount in biggest_first]
    top = min(max(call.n or 3, 1), 5)
    every = ranked[:top]
    living = [(category, amount) for category, amount in ranked if category not in NOT_LIVING_COSTS][:top]

    def ranking(rows: list[tuple[Category, int]]) -> str:
        return listed([f"{category_words(category)} {rupees(amount)}" for category, amount in rows])

    when = f"in an average month ({span})" if months else days.text
    lines = [f"Your biggest outflows {when} were {ranking(every)}."]
    if living:
        lines.append(f"Without EMIs, investments and card payments, they were {ranking(living)}.")
    return answer(call, ledger, chosen, days, lines, [amount for _, amount in every + living])


def balance_on(call: QueryCall, ledger: Ledger) -> QueryResult:
    """The last balance on or before the day. Forgotten payments still count here."""
    days = window(ledger, call.period)
    last = next((r for r in reversed(ledger.rows) if r.date <= days.end), None)
    if last is None:
        raise Missing(f"I have no bank balance on or before {day_text(days.end)}.")
    if days.end == month_end(days.end):
        line = f"Your closing balance at the end of {days.end:%B %Y} was {rupees(last.balance_paise)}."
    else:
        line = f"Your balance on {day_text(days.end)} was {rupees(last.balance_paise)}. "
        line += f"The last transaction up to then was on {day_text(last.date)}."
        if days.end == ledger.as_of:
            line += f" {days.end:%B %Y} is not over, so this is the latest balance, not the month-end one."
    return QueryResult(call.fn, (line,), (last.balance_paise / 100,))


def avg_month_end(call: QueryCall, ledger: Ledger) -> QueryResult:
    spec = call.period
    if spec and spec.kind == "day":
        spec = spec.model_copy(update={"kind": "month"})
    days = window(ledger, spec)
    usual = complete_months(ledger, None) if spec is None or spec.kind == "all" else []
    if usual:  # "usually" is about months that have ended
        days = over_months(usual)
    closing = [[r for r in ledger.rows if r.date <= month_end(month)][-1:] for month in days.months()]
    last_rows = [rows[0] for rows in closing if rows]
    mean = round(sum(r.balance_paise for r in last_rows) / len(last_rows))
    line = f"Your month-end balance averaged {rupees(mean)} over {count_text(len(last_rows), 'month')}, {days.text}."
    if days.end == month_end(days.end):
        return QueryResult(call.fn, (line,), (mean / 100,))
    latest = last_rows[-1]
    balance = rupees(latest.balance_paise)
    line += f" For {days.end:%B %Y} this uses the latest balance, {balance} on {day_text(latest.date)}."
    return QueryResult(call.fn, (line,), (mean / 100, latest.balance_paise / 100))


def largest(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = select(ledger, call, "debit")
    days = window(ledger, call.period)
    rows = visible(ledger, chosen.rows, days)
    if not rows:
        line = f"You have no {chosen.direction}{_scope(chosen)} {days.text}."
        return answer(call, ledger, chosen, days, [line], [])
    biggest = max(r.amount_paise for r in rows)
    same = [r for r in rows if r.amount_paise == biggest]
    lines = [f"Your largest {chosen.direction}{_scope(chosen)} {days.text} was {payment_text(ledger, same[-1])}."]
    if len(same) > 1:
        lines.append(f"The same amount appears {len(same)} times in that period, and this is the latest.")
    return answer(call, ledger, chosen, days, lines, [biggest])


def find_transactions(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = select(ledger, call)
    scope = _scope(chosen)
    if call.amount:
        wanted = round(abs(call.amount) * 100)
        chosen = replace(chosen, rows=[r for r in chosen.rows if abs(r.amount_paise - wanted) * 100 <= wanted])
        scope += f" of {rupees(wanted)}"
    days = window(ledger, call.period)
    rows = visible(ledger, chosen.rows, days)
    if not rows:
        chosen = replace(chosen, note=None)
        return answer(call, ledger, chosen, days, [f"I found no transactions{scope} {days.text}."], [])
    shown = rows[::-1][:MAX_ROWS]
    if len(rows) == 1:
        line = f"I found one transaction{scope} {days.text}: {payment_text(ledger, rows[0])}."
        return answer(call, ledger, chosen, days, [line], [rows[0].amount_paise])
    moved, amounts = [], []
    for direction, verb in (("debit", "paid"), ("credit", "received")):
        if side := [r for r in rows if r.direction == direction]:
            moved.append(f"{verb} {rupees(paise(side))} across {count_text(len(side), 'transaction')}")
            amounts.append(paise(side))
    lead = f"The latest {len(shown)} are" if len(rows) > len(shown) else "They are"
    lines = [
        f"You {listed(moved)}{scope} {days.text}.",
        f"{lead}: {'; '.join(payment_text(ledger, row, with_category=False) for row in shown)}.",
    ]
    return answer(call, ledger, chosen, days, lines, amounts + [r.amount_paise for r in shown])


_FUNCTIONS = {
    QueryName.SPEND: spend,
    QueryName.TOP_CATEGORIES: top_categories,
    QueryName.TYPICAL_MONTH: typical_month,
    QueryName.BALANCE_ON: balance_on,
    QueryName.AVG_MONTH_END: avg_month_end,
    QueryName.LARGEST: largest,
    QueryName.FIND_TRANSACTIONS: find_transactions,
    QueryName.AVG_PAYMENT: avg_payment,
    QueryName.ANNUAL_COST: annual_cost,
    QueryName.SHARE_OF_INCOME: share_of_income,
    QueryName.INCOME_CHANGE: income_change,
    QueryName.WHAT_IF: what_if,
    QueryName.SAVING_NEEDED: saving_needed,
    QueryName.RECALL: recall,
}
