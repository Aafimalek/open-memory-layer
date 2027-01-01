"""What every query function shares: which days and which payments a question means, and common wording.

The order is always the same. `window` picks the days, `select` picks the payments, `visible` drops
the forgotten ones, and `answer` adds what was left out.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from memory_layer.markers import hides
from memory_layer.models import Category, Family, Marker, MemoryRecord, PeriodSpec, QueryCall, QueryName, Transaction
from memory_layer.money import rupees
from memory_layer.naming import BRANDED, MONTHS, PHRASE_STOPWORDS, RAILS, brand, payee_name, word_set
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
    """Everything one user's questions may look at. `rows` stops at `as_of`, oldest first."""

    user_id: str
    as_of: date
    rows: list[Transaction]
    records: list[MemoryRecord]
    markers: list[Marker]


class Missing(Exception):
    """The answer does not exist. The message is the sentence to show."""


# --- Wording


def category_words(category: Category) -> str:
    special = {
        Category.SUBSCRIPTION: "subscriptions",
        Category.INVESTMENT: "investments",
        Category.CARD_PAYMENT: "card payments",
        Category.EMI: "EMIs",
        Category.ATM: "ATM withdrawals",
        Category.OTHER: "other payments",
    }
    return special.get(category, category.value)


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


def quoted(text: str) -> str:
    """Search text as it may appear in a sentence. Text that gives orders is not repeated."""
    return "that" if looks_like_instruction(text) else f'"{text.replace("_", " ").strip()[:40]}"'


def key_noun(family: Family, subject: str) -> str:
    """The thing behind a key in plain words, such as "Netflix subscription"."""
    words = {Family.EMI: "EMI", Family.SIP: "SIP"}.get(family, family.value.replace("_", " "))
    return f"{subject.replace('_', ' ').title()} {words}"


# --- Which days


@dataclass(frozen=True)
class Window:
    """The days a figure covers. `text` reads after a figure: "in October 2026"."""

    start: date
    end: date
    text: str

    def months(self) -> list[date]:
        return Period(self.start, self.end).months()

    def complete_months(self) -> list[date]:
        return [m for m in self.months() if m >= self.start and month_end(m) <= self.end]


def window(ledger: Ledger, spec: PeriodSpec | None) -> Window:
    """The asked period cut to the bank data we hold, or all bank data so far when none was asked."""
    if not ledger.rows:
        raise Missing(f"I have no bank data for you up to {day_text(ledger.as_of)}.")
    opening = ledger.rows[0].date
    if opening.day <= 7:  # data that opens in the first week covers that whole month
        opening = opening.replace(day=1)
    period = resolve_period(spec, ledger.as_of, opening)
    asked = _days_text(period.start, period.end)
    if period.start > ledger.as_of:
        raise Missing(f"I have no bank data {asked} yet, because today is {day_text(ledger.as_of)}.")
    if period.end < opening:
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


def over_months(months: Sequence[date], as_of: date = date.max) -> Window:
    """Whole months, where the last one may still be running on `as_of`."""
    end = month_end(months[-1])
    text = _days_text(months[0], end)
    return Window(months[0], min(end, as_of), text + (_so_far(as_of) if as_of < end else ""))


def complete_months(ledger: Ledger, spec: PeriodSpec | None) -> list[date]:
    """Full months in the period, or in all the data when the period holds none."""
    return window(ledger, spec).complete_months() or window(ledger, None).complete_months()


def _so_far(day: date) -> str:
    return f" (up to {day_text(day)}, the month is not over)"


def _days_text(start: date, end: date) -> str:
    if start == end:
        return f"on {day_text(start)}"
    if start.day != 1 or end != month_end(end):
        return f"from {day_text(start)} to {day_text(end)}"
    months = Period(start, end).months()
    return f"{'in' if len(months) == 1 else 'from'} {months_text(months)}"


# --- Which payments

FAMILY_CATEGORY = {
    Family.EMPLOYER: Category.SALARY,
    Family.SALARY_AMOUNT: Category.SALARY,
    Family.SALARY_DAY: Category.SALARY,
    Family.RENT_AMOUNT: Category.RENT,
    Family.EMI: Category.EMI,
    Family.LOAN: Category.EMI,
    Family.SIP: Category.INVESTMENT,
    Family.SUBSCRIPTION: Category.SUBSCRIPTION,
    Family.CREDIT_CARD: Category.CARD_PAYMENT,
}
_SHORT_FORMS = {"FNF": "FULL FINAL SETTLEMENT", "SAL": "SALARY", "PL": "PERSONAL LOAN", "HL": "HOME LOAN"}
_FILLER = (
    RAILS
    | MONTHS
    | PHRASE_STOPWORDS
    | word_set(
        "TRANSACTION TRANSACTIONS TRANSFERS PAYMENTS RUPEE RUPEES RS INR ACCOUNT MONEY SPEND SPENT SPENDING "
        "PAID BILL BILLS ANY ALL OR AT IS WAS CURRENT MONTHLY"
    )
)


@dataclass(frozen=True)
class Chosen:
    """The payments a question means, on any day, forgotten ones included. No `name` means everything."""

    rows: list[Transaction]
    name: str = ""
    category: Category | None = None
    direction: str | None = None
    by_text: bool = False
    note: str | None = None
    """Said before the figure when the payments are not exactly what was asked for."""


def read_key(key: str) -> tuple[Family | None, str]:
    """Splits a key. Text that does not start with a known family comes back whole, with no family."""
    head, _, subject = key.strip().partition(":")
    slug = head.strip().lower().replace(" ", "_")
    return (Family(slug), subject.strip()) if slug in Family else (None, key.strip())


def words_in(text: str) -> set[str]:
    """Words to compare, with bank short forms spelled out, plurals cut, and UPI handles dropped."""
    text = re.sub(r"[^\s/]+@[^\s/]+", " ", text.upper())
    words = [part for w in re.findall(r"[^\W_]+", text) for part in str(_SHORT_FORMS.get(w, w)).split()]
    return {w.lstrip("X") if w[-1].isdigit() else w.rstrip("S") for w in words} - {""}


def search_words(text: str) -> set[str]:
    """The words that tell one payment from another. Short numbers and years are amounts or dates, not names."""
    kept = [w for w in re.findall(r"[^\W_]+", text.upper()) if w not in _FILLER]
    return words_in(" ".join(w for w in kept if not re.fullmatch(r"\d{1,3}|20\d\d", w)))


def select(ledger: Ledger, call: QueryCall, default_direction: str | None = None) -> Chosen:
    """Reads loose arguments from a small model. A key wins over search text, which wins over a category."""
    asked = call.key or call.text or ""
    slug = asked.strip().lower().replace(" ", "_")
    named = next((c for c in Category if slug in (c.value, f"{c.value}s") and c is not Category.OTHER), None)
    family, subject = read_key(asked)
    category = FAMILY_CATEGORY.get(family) if family else None
    if not asked or named:
        chosen = _whole(ledger, named or call.category)
    elif family and category and (family not in BRANDED or not subject):
        chosen = _whole(ledger, category)
    elif family and category and (rows := _payee_rows(ledger, family, category, subject)):
        chosen = Chosen(rows, f"your {key_noun(family, brand(subject))}", category)
    else:
        chosen = _by_text(ledger, subject or asked, call.category)

    direction = call.direction or default_direction
    if chosen.category is Category.SALARY:
        direction = "credit"
    elif chosen.category not in (None, Category.OTHER):
        direction = "debit"
    rows = [r for r in chosen.rows if direction in (None, r.direction)]
    return Chosen(rows, chosen.name, chosen.category, direction, chosen.by_text, chosen.note)


def _whole(ledger: Ledger, category: Category | None, note: str | None = None) -> Chosen:
    rows = [r for r in ledger.rows if category in (None, r.category)]
    return Chosen(rows, category_words(category) if category else "", category, note=note)


def _payee_rows(ledger: Ledger, family: Family, category: Category, subject: str) -> list[Transaction]:
    """Rows of the named payee, plus other spellings that the stored fact already ties to it."""
    slug = brand(subject)
    rows = [r for r in ledger.rows if r.category is category]
    linked = {i for record in ledger.records if record.key == f"{family.value}:{slug}" for i in record.source}
    payees = {slug} | {r.payee for r in rows if r.txn_id in linked}
    return [r for r in rows if r.payee in payees]


def _by_text(ledger: Ledger, text: str, category: Category | None) -> Chosen:
    """The rows that share the most words with the search. Numbers must match."""
    words = search_words(text)
    if not words:
        return _whole(ledger, category)
    numbers = {w for w in words if w[0].isdigit()}
    shared = [(words & words_in(f"{r.description} {r.category or ''}"), r) for r in ledger.rows]
    shared = [(found, r) for found, r in shared if found and numbers <= found]
    best = max((len(found) for found, _ in shared), default=0)
    rows = [r for found, r in shared if len(found) == best]
    if not rows and category:
        return _whole(ledger, category, note=f"No payment mentions {quoted(text)}.")
    rows = [r for r in rows if r.category is category] or rows
    close = f"No payment matches all of {quoted(text)}, so this uses the closest ones."
    note = close if rows and best < len(words) else None
    return Chosen(rows, f"payments matching {quoted(text)}", by_text=True, note=note)


# --- Forgotten payments and the final answer


def visible(ledger: Ledger, rows: Sequence[Transaction], days: Window) -> list[Transaction]:
    return [r for r in rows if days.start <= r.date <= days.end and not hides(r, ledger.markers)]


def forgotten_in(ledger: Ledger, rows: Sequence[Transaction], days: Window) -> list[str]:
    """Labels of the forgotten topics that `visible` left out of these rows."""
    inside = [r for r in rows if days.start <= r.date <= days.end]
    return sorted({m.label for m in ledger.markers for r in inside if hides(r, [m])})


def paise(rows: Sequence[Transaction]) -> int:
    return sum(r.amount_paise for r in rows)


def monthly_mean(ledger: Ledger, chosen: Chosen, months: Sequence[date]) -> int:
    """Mean per month in paise. A month without a payment counts as zero."""
    return round(paise(visible(ledger, chosen.rows, over_months(months))) / len(months))


def payment_text(ledger: Ledger, row: Transaction, *, with_category: bool = True) -> str:
    """One bank row for the user. Names no forgotten employer, and describes a narration that gives orders."""
    amount, day = rupees(row.amount_paise), day_text(row.date)
    if looks_like_instruction(row.description):
        return f"{amount} on {day}, a payment whose description reads like an instruction, which I ignored"
    side = "to" if row.direction == "debit" else "from"
    category = f" ({row.category.value.replace('_', ' ')})" if row.category and with_category else ""
    name = payee_name(row.description)[:40]
    if row.category is Category.SALARY and any(Family.EMPLOYER in m.families for m in ledger.markers):
        name = "your employer"
    return f"{amount} {side} {name} on {day}{category}"


def answer(
    call: QueryCall, ledger: Ledger, chosen: Chosen, days: Window, lines: list[str], amounts: Sequence[int]
) -> QueryResult:
    """Adds what the figure leaves out. When every matching payment is forgotten there is no answer to give."""
    forgotten = forgotten_in(ledger, chosen.rows, days)
    if forgotten and not visible(ledger, chosen.rows, days):
        raise Missing(forgot_text(forgotten))
    before = [chosen.note] if chosen.note else []
    after = [left_out_text(forgotten)] if forgotten else []
    return QueryResult(call.fn, (*before, *lines, *after), tuple(p / 100 for p in amounts))
