"""What a forget marker covers. Used wherever a fact could be stored, rebuilt, or shown."""

from collections.abc import Sequence

from memory_layer.models import Category, Family, Marker, Transaction
from memory_layer.naming import split_key, subject_hash

_MOST_LOANS_PER_LENDER = 5
_FAMILY_OF = {
    Category.SALARY: Family.SALARY_AMOUNT,
    Category.RENT: Family.RENT_AMOUNT,
    Category.EMI: Family.EMI,
    Category.SUBSCRIPTION: Family.SUBSCRIPTION,
    Category.INVESTMENT: Family.SIP,
    Category.CARD_PAYMENT: Family.CREDIT_CARD,
}


def covers(marker: Marker, key: str) -> bool:
    """For a key of the marker's own user."""
    family, subject = split_key(key)
    return family in marker.families and marker.subject_hash in (None, subject_hash(marker.user_id, subject))


def is_forgotten(key: str, user_id: str, markers: Sequence[Marker]) -> bool:
    return any(m.user_id == user_id and covers(m, key) for m in markers)


def hides(txn: Transaction, markers: Sequence[Marker]) -> bool:
    """True when showing this bank row would reveal a topic the user asked us to forget.

    A row does not say which of two loans from one lender it pays. When either is forgotten, both
    are hidden: showing too little is the safer mistake.
    """
    if txn.category is None or txn.category not in _FAMILY_OF:
        return False
    key = f"{_FAMILY_OF[txn.category]}:{txn.payee}"
    keys = [key, *(f"{key}_{n}" for n in range(2, _MOST_LOANS_PER_LENDER + 1))]
    return any(is_forgotten(k, txn.user_id, markers) for k in keys)
