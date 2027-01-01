"""The fixed set of questions the planner can ask. Every figure the assistant gives comes from here."""

from collections.abc import Callable
from dataclasses import replace

from memory_layer.models import Category, QueryCall, QueryName
from memory_layer.money import rupees
from memory_layer.query_base import (
    Ledger,
    Missing,
    QueryResult,
    Selection,
    answer_from,
    balance_at,
    category_words,
    complete_months,
    count_text,
    day_text,
    fetch,
    forgotten_in,
    listed,
    monthly_mean,
    months_text,
    over_months,
    payment_text,
    total,
    window,
)
from memory_layer.query_facts import annual_cost, avg_payment, income_change, share_of_income, usual_months
from memory_layer.query_match import select
from memory_layer.query_outlook import saving_needed, what_if
from memory_layer.query_recall import recall
from memory_layer.when import month_end

__all__ = ["Ledger", "QueryResult", "run"]

MAX_ROWS = 5
NOT_LIVING_COSTS = (Category.EMI, Category.INVESTMENT, Category.CARD_PAYMENT)
SIDES = (("debit", "paid"), ("credit", "received"))


def run(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Answers one planned call. A question without an answer gives `ok=False` and a line that says why."""
    try:
        return _REGISTRY[call.fn](call, ledger)
    except Missing as missing:
        return QueryResult(call.fn, (str(missing),), (), ok=False)


def _money_moved(chosen: Selection, *, habit: bool = False) -> tuple[str, str]:
    """The verb and the object of a money sentence, such as ("spent", " on food")."""
    everything = "" if habit else " in total"
    if chosen.direction == "credit":
        link = "as" if chosen.category is Category.SALARY else "in"
        return ("receive" if habit else "received"), f" {link} {chosen.name}" if chosen.name else everything
    return ("spend" if habit else "spent"), f" on {chosen.name}" if chosen.name else everything


def _scope(chosen: Selection) -> str:
    """Reads after "transactions": " for food"."""
    if chosen.by_text:
        return chosen.name.removeprefix("payments")
    return f" for {chosen.name}" if chosen.name else ""


def _spending(call: QueryCall, ledger: Ledger) -> Selection:
    chosen = select(ledger, call)
    return replace(chosen, direction=chosen.direction or "debit")


def _spend(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Total and count. Search text may name money in or out, so that goes to the transaction search."""
    chosen = _spending(call, ledger)
    if chosen.by_text:
        return _find_transactions(call.model_copy(update={"direction": None, "amount": None}), ledger)
    days = window(ledger, call.period)
    amount, count = total(ledger, chosen, days)
    verb, what = _money_moved(chosen)
    if not count:
        line = f"You {verb} ₹0{what} {days.text}. There are no such transactions."
        return answer_from(call, ledger, chosen, days, [line], [0])
    lines = [f"You {verb} {rupees(amount)}{what} {days.text}, across {count_text(count, 'transaction')}."]
    paise = [amount]
    months = days.complete_months()
    if len(months) > 1:
        mean = monthly_mean(ledger, chosen, months)
        lines.append(f"The average over complete months, {months_text(months)}, is {rupees(mean)} a month.")
        paise.append(mean)
    return answer_from(call, ledger, chosen, days, lines, paise)


def _typical_month(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = _spending(call, ledger)
    months = complete_months(ledger, call.period)
    if not months:
        so_far = _spend(call.model_copy(update={"period": None}), ledger)
        return replace(so_far, lines=("You have no complete month of bank data yet.", *so_far.lines))
    days = over_months(months)
    mean = monthly_mean(ledger, chosen, months)
    verb, what = _money_moved(chosen, habit=True)
    span = f"{count_text(len(months), 'complete month')}, {months_text(months)}"
    lines = [f"You {verb} {rupees(mean)}{what} in a typical month. This is the average of {span}."]
    paise = [mean]
    if chosen == Selection(direction="debit") and not forgotten_in(ledger, Selection(), days):
        left = monthly_mean(ledger, Selection(direction="credit"), months) - mean
        lines.append(f"Money in minus money out is {rupees(left)} a month over the same months.")
        paise.append(left)
    return answer_from(call, ledger, chosen, days, lines, paise)


def _top_categories(call: QueryCall, ledger: Ledger) -> QueryResult:
    """Ranks every outflow, then living costs alone. With no period it ranks the average month."""
    typical = call.period is None or call.period.kind == "all"
    months, span = usual_months(ledger) if typical else ([], "")
    days = over_months(months) if months else window(ledger, call.period)
    chosen = Selection(direction="debit")
    order = "GROUP BY category ORDER BY SUM(amount_paise) DESC, category"
    found = fetch(ledger, chosen, days, "category, SUM(amount_paise)", order)
    if not found:
        return answer_from(call, ledger, chosen, days, [f"You have no payments out {days.text}."], [])
    ranked = [(Category(str(name)), round(int(paise) / (len(months) or 1))) for name, paise in found]
    top = min(max(call.n or 3, 1), 5)
    every = ranked[:top]
    living = [(category, paise) for category, paise in ranked if category not in NOT_LIVING_COSTS][:top]
    when = f"in an average month ({span})" if months else days.text
    lines = [f"Your biggest outflows {when} were {_ranking(every)}."]
    if living:
        lines.append(f"Without EMIs, investments and card payments, they were {_ranking(living)}.")
    return answer_from(call, ledger, chosen, days, lines, [paise for _, paise in every + living])


def _ranking(rows: list[tuple[Category, int]]) -> str:
    return listed([f"{category_words(category)} {rupees(paise)}" for category, paise in rows])


def _balance_on(call: QueryCall, ledger: Ledger) -> QueryResult:
    days = window(ledger, call.period)
    found = balance_at(ledger, days.end)
    if found is None:
        raise Missing(f"I have no bank balance on or before {day_text(days.end)}.")
    balance, row_day = found
    if days.end == month_end(days.end):
        line = f"Your closing balance at the end of {days.end:%B %Y} was {rupees(balance)}."
    else:
        line = f"Your balance on {day_text(days.end)} was {rupees(balance)}. "
        line += f"The last transaction up to then was on {day_text(row_day)}."
        if days.end == ledger.as_of:
            line += f" {days.end:%B %Y} is not over, so this is the latest balance, not the month-end one."
    return QueryResult(call.fn, (line,), (balance / 100,))


def _avg_month_end(call: QueryCall, ledger: Ledger) -> QueryResult:
    spec = call.period
    if spec and spec.kind == "day":
        spec = spec.model_copy(update={"kind": "month"})
    days = window(ledger, spec)
    usual = complete_months(ledger, None) if spec is None or spec.kind == "all" else []
    if usual:  # "usually" is about months that have ended
        days = over_months(usual)
    closing = [found for month in days.months() if (found := balance_at(ledger, month_end(month)))]
    mean = round(sum(balance for balance, _ in closing) / len(closing))
    line = f"Your month-end balance averaged {rupees(mean)} over {count_text(len(closing), 'month')}, {days.text}."
    if days.end == month_end(days.end):
        return QueryResult(call.fn, (line,), (mean / 100,))
    latest, row_day = closing[-1]
    line += f" For {days.end:%B %Y} this uses the latest balance, {rupees(latest)} on {day_text(row_day)}."
    return QueryResult(call.fn, (line,), (mean / 100, latest / 100))


def _largest(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = _spending(call, ledger)
    days = window(ledger, call.period)
    ids = fetch(ledger, chosen, days, "txn_id", "ORDER BY amount_paise DESC, date DESC, seq DESC LIMIT 1")
    if not ids:
        line = f"You have no {chosen.direction}{_scope(chosen)} {days.text}."
        return answer_from(call, ledger, chosen, days, [line], [])
    row = next(r for r in ledger.rows() if r.txn_id == ids[0][0])
    lines = [f"Your largest {chosen.direction}{_scope(chosen)} {days.text} was {payment_text(ledger, row)}."]
    [(same,)] = fetch(ledger, chosen, days, "COUNT(*)", f"AND amount_paise = {row.amount_paise}")
    if int(same) > 1:
        lines.append(f"The same amount appears {same} times in that period, and this is the latest.")
    return answer_from(call, ledger, chosen, days, lines, [row.amount_paise])


def _find_transactions(call: QueryCall, ledger: Ledger) -> QueryResult:
    chosen = select(ledger, call)
    scope = _scope(chosen)
    if call.amount:
        chosen = replace(chosen, amount_paise=round(abs(call.amount) * 100))
        scope += f" of {rupees(abs(call.amount) * 100)}"
    days = window(ledger, call.period)
    _, count = total(ledger, chosen, days)
    if not count:
        chosen = replace(chosen, note=None)
        return answer_from(call, ledger, chosen, days, [f"I found no transactions{scope} {days.text}."], [])
    latest = [r[0] for r in fetch(ledger, chosen, days, "txn_id", f"ORDER BY date DESC, seq DESC LIMIT {MAX_ROWS}")]
    rows = {r.txn_id: r for r in ledger.rows()}
    shown = [rows[str(i)] for i in latest]
    if count == 1:
        line = f"I found one transaction{scope} {days.text}: {payment_text(ledger, shown[0])}."
        return answer_from(call, ledger, chosen, days, [line], [shown[0].amount_paise])
    sides = [
        (verb, *total(ledger, replace(chosen, direction=side), days))
        for side, verb in SIDES
        if chosen.direction in (None, side)
    ]
    sums = [
        (f"{verb} {rupees(amount)} across {count_text(n, 'transaction')}", amount) for verb, amount, n in sides if n
    ]
    lead = f"The latest {len(shown)} are" if count > len(shown) else "They are"
    lines = [
        f"You {listed([text for text, _ in sums])}{scope} {days.text}.",
        f"{lead}: {'; '.join(payment_text(ledger, row, with_category=False) for row in shown)}.",
    ]
    paise = [amount for _, amount in sums] + [row.amount_paise for row in shown]
    return answer_from(call, ledger, chosen, days, lines, paise)


_REGISTRY: dict[QueryName, Callable[[QueryCall, Ledger], QueryResult]] = {
    QueryName.SPEND: _spend,
    QueryName.TOP_CATEGORIES: _top_categories,
    QueryName.TYPICAL_MONTH: _typical_month,
    QueryName.BALANCE_ON: _balance_on,
    QueryName.AVG_MONTH_END: _avg_month_end,
    QueryName.LARGEST: _largest,
    QueryName.FIND_TRANSACTIONS: _find_transactions,
    QueryName.AVG_PAYMENT: avg_payment,
    QueryName.ANNUAL_COST: annual_cost,
    QueryName.SHARE_OF_INCOME: share_of_income,
    QueryName.INCOME_CHANGE: income_change,
    QueryName.WHAT_IF: what_if,
    QueryName.SAVING_NEEDED: saving_needed,
    QueryName.RECALL: recall,
}
