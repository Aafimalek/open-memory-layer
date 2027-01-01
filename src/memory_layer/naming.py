"""One naming rule for keys, shared by bank narrations and chat.

A brand subject is the payee's first distinctive word: "FITZONE GYM" and "Fitzone" both
give `fitzone`. A phrase subject keeps every content word: "my sister's wedding" gives
`sister_wedding`.
"""

import hashlib
import re

from memory_layer.models import SINGLETONS, Family

BRANDED = frozenset(
    {
        Family.EMI,
        Family.EMI_REMAINING,
        Family.LOAN,
        Family.SIP,
        Family.SUBSCRIPTION,
        Family.CREDIT_CARD,
    }
)


def word_set(words: str) -> frozenset[str]:
    return frozenset(words.split())


MONTHS = word_set(
    "JAN FEB MAR APR MAY JUN JUL AUG SEP SEPT OCT NOV DEC JANUARY FEBRUARY MARCH APRIL JUNE "
    "JULY AUGUST SEPTEMBER OCTOBER NOVEMBER DECEMBER"
)
RAILS = word_set(
    "UPI NEFT IMPS RTGS NACH ACH ECS POS SI CR DR CREDIT DEBIT BILLPAY BBPS P2P P2M P2A AUTOPAY "
    "MANDATE TRANSFER TRF PAYMENT PAY TO FROM BY FOR OF THE REF TXN INSTALMENT INSTALLMENT "
    "AC ACCT"
)
COMPANY = word_set("PVT PRIVATE LTD LIMITED LLP INC CORP CO COM INDIA IN")
GENERIC = word_set(
    "SALARY SAL PAYROLL WAGES RENT EMI SIP MF MUTUAL FUND FUNDS LOAN HOME HOUSING PERSONAL CAR AUTO "
    "VEHICLE EDUCATION PL HL AL CARD CARDS GYM MEMBERSHIP SUBSCRIPTION PREMIUM PLAN ELECTRICITY "
    "BROADBAND FINANCE FINANCIAL BANK FNF SETTLEMENT FINAL ATM WDL CASH"
)
PHRASE_STOPWORDS = word_set(
    "MY OUR THE A AN FOR TO OF IN ON AND S THIS THAT NEXT LAST NEW WITH ABOUT YEARLY ANNUAL MONTHLY USUAL"
)


def _words(text: str) -> list[str]:
    """Upper-case words, without possessives, handles, or anything that holds a digit."""
    text = re.sub(r"[^\s/]+@[^\s/]+", " ", text)
    text = re.sub(r"['’]s\b", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bA/C\b", " ", text, flags=re.IGNORECASE)
    return [w.upper() for w in re.findall(r"[^\W_]+", text) if not any(c.isdigit() for c in w)]


def payee_name(narration: str) -> str:
    """The payee in plain words: "NEFT CR-LUMEN ANALYTICS PVT LTD-SALARY JUL" gives "Lumen Analytics"."""
    handle = re.match(r"UPI/\d+/([^/]+)/", narration)
    words = _words(handle[1] if handle else narration)
    kept = [w for w in words if w not in RAILS | COMPANY | GENERIC | MONTHS]
    return " ".join(kept or words[:1]).title()


def brand(text: str) -> str:
    """The first distinctive word, as a slug. Empty when the text holds no usable word."""
    words = [w for w in _words(text) if w not in RAILS | COMPANY | MONTHS]
    distinctive = [w for w in words if w not in GENERIC and len(w) > 1]
    return (distinctive or words or [""])[0].lower()


def phrase(text: str) -> str:
    """Every content word, as a slug."""
    words = _words(text)
    return "_".join(w.lower() for w in words if w not in PHRASE_STOPWORDS) or "_".join(w.lower() for w in words)


def make_key(family: Family, subject: str) -> str:
    if family in SINGLETONS:
        return family.value
    slug = brand(subject) if family in BRANDED else phrase(subject)
    if not slug:
        raise ValueError(f"{family} needs a subject")
    return f"{family}:{slug}"


def split_key(key: str) -> tuple[Family, str]:
    family, _, subject = key.partition(":")
    return Family(family), subject


def subject_hash(user_id: str, subject: str) -> str:
    """Keeps a forgotten payee's name out of plain sight. Short names can still be guessed."""
    return hashlib.sha256(f"{user_id}|{subject}".encode()).hexdigest()[:16]
