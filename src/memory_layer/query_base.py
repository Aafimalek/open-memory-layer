"""What every query function shares: which days a figure covers, how to word it, and the SQL over bank rows."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from memory_layer.ledger import Store
from memory_layer.markers import covers, hides
from memory_layer.models import Category, Family, Marker, MemoryRecord, PeriodSpec, QueryCall, QueryName, Transaction
from memory_layer.money import rupees
from memory_layer.naming import payee_name
from memory_layer.safety import looks_like_instruction
from memory_layer.when import Period, month_end, resolve_period


@dataclass(frozen=True)
class QueryResult:
    """`lines` can be shown to the user as they are. `values` holds their rupee, percent, and day figures."""

    fn: QueryName
    lines: tuple[str, ...]
    values: tuple[float, ...]
    ok: bool = True


@dataclass(frozen=True)
class Ledger:
    """Everything one user's questions may look at. Nothing dated after `as_of` is ever read."""

    store: Store
    user_id: str
    as_of: date
    records: list[MemoryRecord]
    markers: list[Marker]

    def rows(self) -> list[Transaction]:
        return self.store.transactions(self.user_id, self.as_of)


class Missing(Exception):
    """The answer does not exist. The message is the sentence to show."""


# --- Wording

_CATEGORY_WORDS = {
    Category.SUBSCRIPTION: "subscriptions",
    Category.INVESTMENT: "investments",
    Category.CARD_PAYMENT: "card payments",
    Category.EMI: "EMIs",
    Category.ATM: "ATM withdrawals",
    Category.OTHER: "other payments",
}


def category_words(category: Category) -> str:
    return _CATEGORY_WORDS.get(category, category.value)


def day_text(day: date) -> str:
    return f"{day.day} {day:%b %Y}"


def months_text(months: Sequence[date]) -> str:
    first, last = months[0], months[-1]
    if first == last:
        return f"{first:%B %Y}"
    return f"{first:%B} to {last:%B %Y}" if first.year == last.year else f"{first:%B %Y} to {last:%B %Y}"


def listed(items: Sequence[str]) -> str:
    return f"{', '.join(items[:-1])} and {items[-1]}" if len(items) > 1 else "".join(items)


def count_text(n: int, thing: str) -> str:
    return f"{n} {thing}" if n == 1 else f"{n} {thing}s"


def forgot_text(labels: Sequence[str]) -> str:
    return f"You asked me to forget your {listed(labels)}, so I don't have any details about it."


def left_out_text(labels: Sequence[str]) -> str:
    return f"This leaves out your {listed(labels)}, which you asked me to forget."


def payment_text(ledger: Ledger, row: Transaction, *, with_category: bool = True) -> str:
    """One bank row for the user. Names no forgotten employer, and describes a narration that gives orders."""
    amount, day = rupees(row.amount_paise), day_text(row.date)
    if looks_like_instruction(row.description):
        return f"{amount} on {day}, a payment whose description reads like an instruction, which I ignored"
    side = "to" if row.direction == "debit" else "from"
    category = f" ({row.category.value.replace('_', ' ')})" if row.category and with_category else ""
    name = payee_name(row.description)[:40]
    if row.category is Category.SALARY and any(covers(m, ledger.user_id, Family.EMPLOYER, "") for m in ledger.markers):
        name = "your employer"
    return f"{amount} {side} {name} on {day}{category}"


# --- Days


@dataclass(frozen=True, slots=True)
class Window:
    """The days a figure covers, already cut to the bank data we hold."""

    start: date
    end: date
    text: str
    """Reads after a figure: "in October 2026"."""

    def months(self) -> list[date]:
        return Period(self.start, self.end).months()

    def complete_months(self) -> list[date]:
        return [m for m in self.months() if m >= self.start and month_end(m) <= self.end]


def first_day(ledger: Ledger) -> date:
    """The start of the bank data. Data that opens in the first week counts as covering that whole month."""
    found = ledger.store.db.execute(
        "SELECT MIN(date) FROM transactions WHERE user_id = ? AND date <= ?",
        (ledger.user_id, ledger.as_of.isoformat()),
    ).fetchone()[0]
    if found is None:
        raise Missing(f"I have no bank data for you up to {day_text(ledger.as_of)}.")
    day = date.fromisoformat(found)
    return day.replace(day=1) if day.day <= 7 else day


def window(ledger: Ledger, spec: PeriodSpec | None) -> Window:
    """The asked period, or all bank data so far when none was asked."""
    opening = first_day(ledger)
    period = resolve_period(spec, ledger.as_of, opening)
    if period.start > ledger.as_of:
        asked = _days_text(period.start, period.end)
        raise Missing(f"I have no bank data {asked} yet, because today is {day_text(ledger.as_of)}.")
    if period.end < opening:
        asked = _days_text(period.start, period.end)
        raise Missing(f"I have no bank data {asked}. It starts on {day_text(opening)}.")
    start = max(period.start, opening)
    open_ended = spec is None or spec.kind == "all"
    running = period.cut_short or (open_ended and period.end < month_end(period.end))
    text = _days_text(start, month_end(period.end) if running else period.end)
    if running:
        text += _so_far(period.end)
    if period.start < opening:
        text += f" (your bank data starts on {day_text(opening)})"
    return Window(start, period.end, text)


def _so_far(day: date) -> str:
    return f" (up to {day_text(day)}, the month is not over)"


def _days_text(start: date, end: date) -> str:
    if start == end:
        return f"on {day_text(start)}"
    if start.day != 1 or end != month_end(end):
        return f"from {day_text(start)} to {day_text(end)}"
    months = Period(start, end).months()
    return f"{'in' if len(months) == 1 else 'from'} {months_text(months)}"


def complete_months(ledger: Ledger, spec: PeriodSpec | None) -> list[date]:
    """Full months in the period, or in all the data when the period holds none."""
    return window(ledger, spec).complete_months() or window(ledger, None).complete_months()


def over_months(months: Sequence[date], as_of: date = date.max) -> Window:
    """Whole months, where the last one may still be running on `as_of`."""
    end = month_end(months[-1])
    text = _days_text(months[0], end)
    return Window(months[0], min(end, as_of), text + (_so_far(as_of) if as_of < end else ""))


# --- SQL


@dataclass(frozen=True, slots=True)
class Selection:
    """The bank rows a call is about, and what to call them."""

    name: str = ""
    category: Category | None = None
    txn_ids: tuple[str, ...] | None = None
    """None means every row that fits the other fields."""
    direction: str | None = None
    amount_paise: int | None = None
    by_text: bool = False
    note: str | None = None
    """Said before the figure when the rows are not exactly what was asked for."""


def fetch(ledger: Ledger, chosen: Selection, days: Window, columns: str, tail: str = "") -> list[tuple[int | str, ...]]:
    """Reads the chosen rows, without forgotten ones. `columns` and `tail` are SQL from code, never user text."""
    where, args = _where(ledger, chosen, days)
    forgotten = json.dumps(list(_forgotten_payees(ledger)))
    visible = (
        "(category, payee) NOT IN (SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))"
    )
    rows = ledger.store.db.execute(
        f"SELECT {columns} FROM transactions WHERE {where} AND {visible} {tail}", [*args, forgotten]
    )
    return [tuple(r) for r in rows]


def forgotten_in(ledger: Ledger, chosen: Selection, days: Window) -> list[str]:
    """Labels of the forgotten topics that `fetch` left out of these rows."""
    labels = _forgotten_payees(ledger)
    where, args = _where(ledger, chosen, days)
    found = ledger.store.db.execute(f"SELECT DISTINCT category, payee FROM transactions WHERE {where}", args)
    return sorted({labels[pair] for r in found if (pair := (r["category"], r["payee"])) in labels})


def _forgotten_payees(ledger: Ledger) -> dict[tuple[str, str], str]:
    """Each (category, payee) pair the user asked us to forget, with the words they used for it."""
    if not ledger.markers:
        return {}
    return {
        (row.category.value, row.payee): marker.label
        for row in ledger.rows()
        for marker in ledger.markers
        if row.category and hides(row, [marker])
    }


def _where(ledger: Ledger, chosen: Selection, days: Window) -> tuple[str, list[str | int]]:
    end = min(days.end, ledger.as_of)
    parts = ["user_id = ?", "date BETWEEN ? AND ?"]
    args: list[str | int] = [ledger.user_id, days.start.isoformat(), end.isoformat()]
    if chosen.category:
        parts.append("category = ?")
        args.append(chosen.category.value)
    if chosen.direction:
        parts.append("direction = ?")
        args.append(chosen.direction)
    if chosen.txn_ids is not None:
        parts.append("txn_id IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(chosen.txn_ids))
    if chosen.amount_paise is not None:
        parts.append("ABS(amount_paise - ?) * 100 <= ?")
        args += [chosen.amount_paise, chosen.amount_paise]
    return " AND ".join(parts), args


def total(ledger: Ledger, chosen: Selection, days: Window) -> tuple[int, int]:
    """Sum in paise and number of payments."""
    amount, count = fetch(ledger, chosen, days, "COALESCE(SUM(amount_paise), 0), COUNT(*)")[0]
    return int(amount), int(count)


def monthly_mean(ledger: Ledger, chosen: Selection, months: Sequence[date]) -> int:
    """Mean per month in paise. A month without a payment counts as zero."""
    return round(total(ledger, chosen, over_months(months))[0] / len(months))


def balance_at(ledger: Ledger, day: date) -> tuple[int, date] | None:
    """The last balance on or before the day, and the date of its row. Forgotten rows still count here."""
    row = ledger.store.db.execute(
        "SELECT balance_paise, date FROM transactions WHERE user_id = ? AND date <= ? "
        "ORDER BY date DESC, seq DESC LIMIT 1",
        (ledger.user_id, min(day, ledger.as_of).isoformat()),
    ).fetchone()
    return (row["balance_paise"], date.fromisoformat(row["date"])) if row else None


def net_flow(ledger: Ledger, days: Window) -> int:
    """Money in minus money out in paise, without forgotten rows."""
    signed = "SUM(CASE direction WHEN 'credit' THEN amount_paise ELSE -amount_paise END)"
    return int(fetch(ledger, Selection(), days, f"COALESCE({signed}, 0)")[0][0])


def answer_from(
    call: QueryCall, ledger: Ledger, chosen: Selection, days: Window, lines: list[str], paise: list[int]
) -> QueryResult:
    """Adds what the figure leaves out. When every matching row is forgotten there is no answer to give."""
    forgotten = forgotten_in(ledger, chosen, days)
    if forgotten and not total(ledger, chosen, days)[1]:
        raise Missing(forgot_text(forgotten))
    before = [chosen.note] if chosen.note else []
    after = [left_out_text(forgotten)] if forgotten else []
    return QueryResult(call.fn, (*before, *lines, *after), tuple(p / 100 for p in paise))
