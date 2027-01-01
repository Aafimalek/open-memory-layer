"""Small builders for query tests: one user's bank rows written as short tuples."""

from datetime import date, datetime
from typing import Any

from memory_layer.ledger import Store
from memory_layer.models import Category, Family, Marker, MemoryRecord, PeriodSpec, QueryCall, QueryName, Transaction
from memory_layer.naming import brand, subject_hash
from memory_layer.queries import run
from memory_layer.query_base import Ledger, QueryResult

Row = tuple[str, str, float, Category]
"""(date, narration, signed rupees, category). A negative amount is a debit."""


def ledger(
    rows: list[Row],
    as_of: date = date(2026, 9, 20),
    records: list[MemoryRecord] | None = None,
    markers: list[Marker] | None = None,
) -> Ledger:
    """User U with an opening balance of 1 lakh, next to another user whose rows must never count."""
    store = Store()
    balance, built = 100_000_00, []
    for n, (day, text, rupees, category) in enumerate(rows, start=1):
        paise = round(rupees * 100)
        balance += paise
        built.append(
            Transaction(
                txn_id=f"T{n}",
                user_id="U",
                date=date.fromisoformat(day),
                description=text,
                amount_paise=abs(paise),
                direction="credit" if paise > 0 else "debit",
                balance_paise=balance,
                category=category,
                payee=brand(text),
            )
        )
    other = Transaction("X1", "V", date(2026, 8, 1), "SWIGGY", 99_999_00, "debit", 0, Category.FOOD, "swiggy")
    store.add_transactions([*built, other])
    return Ledger("U", as_of, store.transactions("U", as_of), records or [], markers or [])


def ask(book: Ledger, fn: QueryName, **given: Any) -> QueryResult:
    blank = dict.fromkeys(("category", "key", "period", "direction", "text", "amount", "one_off", "n"))
    return run(QueryCall.model_validate({"fn": fn, **blank, **given}), book)


def month(number: int) -> PeriodSpec:
    return PeriodSpec(kind="month", year=2026, month=number, day=None, end_year=None, end_month=None, n=None)


def said(result: QueryResult) -> str:
    return " ".join(result.lines)


def forgot(label: str, *families: Family, subject: str | None = None) -> Marker:
    hashed = subject_hash("U", subject) if subject else None
    return Marker(
        user_id="U", families=families, subject_hash=hashed, label=label, requested_at=datetime(2026, 9, 1, 10)
    )
