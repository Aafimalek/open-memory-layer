"""What a forget marker covers. Used wherever a fact could be stored, rebuilt, or shown."""

from collections.abc import Sequence

from memory_layer.models import Category, Family, Marker, Transaction
from memory_layer.naming import split_key, subject_hash

_FAMILY_OF = {
    Category.SALARY: Family.SALARY_AMOUNT,
    Category.RENT: Family.RENT_AMOUNT,
    Category.EMI: Family.EMI,
    Category.SUBSCRIPTION: Family.SUBSCRIPTION,
    Category.INVESTMENT: Family.SIP,
    Category.CARD_PAYMENT: Family.CREDIT_CARD,
}


def covers(marker: Marker, user_id: str, family: Family, subject: str) -> bool:
    return (
        marker.user_id == user_id
        and family in marker.families
        and marker.subject_hash in (None, subject_hash(user_id, subject))
    )


def is_forgotten(key: str, user_id: str, markers: Sequence[Marker]) -> bool:
    family, subject = split_key(key)
    return any(covers(m, user_id, family, subject) for m in markers)


def hides(txn: Transaction, markers: Sequence[Marker]) -> bool:
    """True when showing this bank row would reveal a topic the user asked us to forget."""
    family = _FAMILY_OF.get(txn.category) if txn.category else None
    return family is not None and any(covers(m, txn.user_id, family, txn.payee) for m in markers)
