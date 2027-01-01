"""From a loose key, category, or search text to the bank rows it means.

Call arguments come from a small model, so a key that fits nothing is read as search text.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from memory_layer.models import Category, Family, QueryCall, Transaction
from memory_layer.naming import BRANDED, MONTHS, PHRASE_STOPWORDS, RAILS, brand
from memory_layer.query_base import Ledger, Selection, category_words
from memory_layer.safety import looks_like_instruction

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
_FAMILY_WORDS = {Family.EMI: "EMI", Family.SIP: "SIP"}
_SHORT_FORMS = {"FNF": "FULL FINAL SETTLEMENT", "SAL": "SALARY", "PL": "PERSONAL LOAN", "HL": "HOME LOAN"}
_MONEY_WORDS = (
    "TRANSACTION TRANSACTIONS TRANSFERS PAYMENTS RUPEE RUPEES RS INR ACCOUNT MONEY SPEND SPENT SPENDING "
    "PAID BILL BILLS ANY ALL OR AT IS WAS CURRENT MONTHLY"
)
_FILLER = RAILS | MONTHS | PHRASE_STOPWORDS | frozenset(_MONEY_WORDS.split())


def key_noun(family: Family, subject: str) -> str:
    """The thing behind a key in plain words, such as "Netflix subscription"."""
    words = _FAMILY_WORDS.get(family, family.value.replace("_", " "))
    return f"{subject.replace('_', ' ').title()} {words}"


def read_key(key: str) -> tuple[Family | None, str]:
    """Splits a key. Text that does not start with a known family comes back whole, with no family."""
    head, _, subject = key.strip().partition(":")
    slug = head.strip().lower().replace(" ", "_")
    return (Family(slug), subject.strip()) if slug in Family else (None, key.strip())


def quoted(text: str) -> str:
    """Search text as it may appear in a sentence. Text that gives orders is not repeated."""
    return "that" if looks_like_instruction(text) else f'"{text.replace("_", " ").strip()[:40]}"'


def words_in(text: str) -> set[str]:
    """Words to compare, with bank short forms spelled out, plurals cut, and UPI handles dropped."""
    text = re.sub(r"[^\s/]+@[^\s/]+", " ", text.upper())
    words = [part for w in re.findall(r"[^\W_]+", text) for part in str(_SHORT_FORMS.get(w, w)).split()]
    return {w.lstrip("X") if w[-1].isdigit() else w.rstrip("S") for w in words} - {""}


def search_words(text: str) -> set[str]:
    """The words that tell one payment from another. Short numbers and years are amounts or dates, not names."""
    kept = [w for w in re.findall(r"[^\W_]+", text.upper()) if w not in _FILLER]
    return words_in(" ".join(w for w in kept if not re.fullmatch(r"\d{1,3}|20\d\d", w)))


def select(ledger: Ledger, call: QueryCall) -> Selection:
    """The rows a call is about. A key wins over search text, which wins over a category."""
    chosen = _by_words(ledger, call)
    direction = call.direction
    if chosen.category is Category.SALARY:
        direction = "credit"
    elif chosen.category not in (None, Category.OTHER):
        direction = "debit"
    return replace(chosen, direction=direction)


def _by_words(ledger: Ledger, call: QueryCall) -> Selection:
    asked = call.key or call.text
    if not asked:
        return _whole(call.category)
    if named := _category_named(asked):
        return _whole(named)
    family, subject = read_key(asked)
    category = FAMILY_CATEGORY.get(family) if family else None
    if family and category:
        if family not in BRANDED or not subject:
            return _whole(category)
        if ids := _payee_rows(ledger, family, category, subject):
            return Selection(f"your {key_noun(family, brand(subject))}", category, ids)
    return _by_text(ledger, subject or asked, call.category)


def _whole(category: Category | None) -> Selection:
    return Selection(category_words(category), category) if category else Selection()


def _category_named(text: str) -> Category | None:
    slug = text.strip().lower().replace(" ", "_")
    return next((c for c in Category if slug in (c.value, f"{c.value}s") and c is not Category.OTHER), None)


def _payee_rows(ledger: Ledger, family: Family, category: Category, subject: str) -> tuple[str, ...]:
    """Rows of the named payee, plus other spellings that the stored fact already ties to it."""
    slug = brand(subject)
    rows = [r for r in ledger.rows() if r.category is category]
    linked = {i for record in ledger.records if record.key == f"{family.value}:{slug}" for i in record.source}
    payees = {slug} | {r.payee for r in rows if r.txn_id in linked}
    return tuple(r.txn_id for r in rows if r.payee in payees)


def _by_text(ledger: Ledger, text: str, category: Category | None) -> Selection:
    words = search_words(text)
    if not words:
        return _whole(category)
    rows, exact = _closest(ledger.rows(), words)
    if not rows and category:
        return replace(_whole(category), note=f"No payment mentions {quoted(text)}.")
    rows = [r for r in rows if r.category is category] or rows
    note = None if exact or not rows else f"No payment matches all of {quoted(text)}, so this uses the closest ones."
    return Selection(
        f"payments matching {quoted(text)}", txn_ids=tuple(r.txn_id for r in rows), by_text=True, note=note
    )


def _closest(rows: Sequence[Transaction], words: set[str]) -> tuple[list[Transaction], bool]:
    """The rows that share the most words with the search, and whether they share all. Numbers must match."""
    numbers = {w for w in words if w[0].isdigit()}
    found = [(words & words_in(f"{r.description} {r.category or ''}"), r) for r in rows]
    scored = [(len(shared), r) for shared, r in found if shared and numbers <= shared]
    best = max((score for score, _ in scored), default=0)
    return [r for score, r in scored if score == best], best == len(words)
