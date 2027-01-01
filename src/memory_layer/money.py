"""Amounts in text: reading "28k" and "2 lakh", and writing paise as rupees."""

import re
from decimal import Decimal

_SCALE = {
    "k": 1_000,
    "thousand": 1_000,
    "hazar": 1_000,
    "l": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "cr": 10_000_000,
    "crore": 10_000_000,
    "crores": 10_000_000,
}
_NUMBER = re.compile(
    r"(?<![\w.])(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)\s*("
    + "|".join(sorted(_SCALE, key=len, reverse=True))
    + r")?(?:rs|inr)?\b",
    re.IGNORECASE,
)


def numbers_in(text: str) -> list[float]:
    """Every number in the text with its scale word applied: "1.1 lakh" gives 110000."""
    found = []
    for digits, scale in _NUMBER.findall(text):
        value = Decimal(digits.replace(",", ""))
        found.append(float(value * _SCALE.get(scale.lower(), 1)))
    return found


def to_paise(text: str) -> int:
    return int(Decimal(text) * 100)


def rupees(paise: int | float) -> str:
    """Indian digit grouping: 14203800 paise gives "₹1,42,038". Paise show only when present."""
    whole, part = divmod(abs(round(paise)), 100)
    digits = str(whole)
    head, tail = digits[:-3], digits[-3:]
    while head:
        tail = f"{head[-2:]},{tail}"
        head = head[:-2]
    sign = "-" if paise < 0 else ""
    return f"{sign}₹{tail}" + (f".{part:02d}" if part else "")
