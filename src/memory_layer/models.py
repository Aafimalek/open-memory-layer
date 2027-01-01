"""The shared vocabulary. Every module speaks in these types.

Evidence goes in, MemoryRecords come out, and nothing else describes a fact.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict

Value = int | float | str


class Category(StrEnum):
    SALARY = "salary"
    RENT = "rent"
    EMI = "emi"
    SUBSCRIPTION = "subscription"
    INVESTMENT = "investment"
    CARD_PAYMENT = "card_payment"
    FOOD = "food"
    GROCERIES = "groceries"
    SHOPPING = "shopping"
    TRANSPORT = "transport"
    UTILITIES = "utilities"
    ATM = "atm"
    OTHER = "other"


class Family(StrEnum):
    """The part of a key before the colon. Singletons are a whole key on their own."""

    EMPLOYER = "employer"
    SALARY_AMOUNT = "salary_amount"
    SALARY_DAY = "salary_day"
    RENT_AMOUNT = "rent_amount"
    LOCATION_CITY = "location_city"
    HOME_LOAN_PAYER = "home_loan_payer"
    EMI = "emi"
    EMI_REMAINING = "emi_remaining"
    LOAN = "loan"
    SIP = "sip"
    SUBSCRIPTION = "subscription"
    CREDIT_CARD = "credit_card"
    GOAL = "goal"
    PLAN = "plan"
    EXPECTED_INCOME = "expected_income"
    PREFERENCE = "preference"
    OTHER = "other"


SINGLETONS = frozenset(
    {
        Family.EMPLOYER,
        Family.SALARY_AMOUNT,
        Family.SALARY_DAY,
        Family.RENT_AMOUNT,
        Family.LOCATION_CITY,
        Family.HOME_LOAN_PAYER,
    }
)


class FactType(StrEnum):
    OBSERVED = "observed"
    STATED = "stated"
    INFERRED = "inferred"


class Status(StrEnum):
    CURRENT = "current"
    SUPERSEDED = "superseded"
    SCHEDULED = "scheduled"
    CANCELLED = "cancelled"
    CONFLICT = "conflict"


class Op(StrEnum):
    ASSERT = "assert"
    END = "end"


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


@dataclass(frozen=True, slots=True)
class Transaction:
    txn_id: str
    user_id: str
    date: date
    description: str
    amount_paise: int
    direction: Literal["debit", "credit"]
    balance_paise: int
    category: Category | None = None
    payee: str = ""


@dataclass(frozen=True, slots=True)
class Turn:
    conversation_id: str
    user_id: str
    index: int
    ts: datetime
    text: str

    @property
    def ref(self) -> str:
        return f"{self.conversation_id}#{self.index}"


@dataclass(frozen=True, slots=True)
class Probe:
    probe_id: str
    user_id: str
    asked_on: date
    question: str


class Evidence(Frozen):
    """One thing we know about one key, from the bank or from the user.

    Observed evidence covers one run of equal payments: `effective_from` is the first
    payment, `last_seen` the latest. Stated evidence covers one claim.
    """

    key: str
    op: Op = Op.ASSERT
    value: Value | None
    origin: FactType
    effective_from: date
    recorded_at: datetime
    source: tuple[str, ...]
    confidence: float
    last_seen: date | None = None
    changed: bool = False
    """The user said this is a change that starts at `effective_from`, not a description of now."""
    due: date | None = None
    """When a goal, plan, or expected income falls due."""
    label: str = ""
    """Plain words for the subject, such as "personal loan". Used to match forget requests."""


class Marker(Frozen):
    """A topic the user asked us to forget. Holds no amount and no payee name."""

    user_id: str
    families: tuple[Family, ...]
    subject_hash: str | None
    """None covers every subject in these families."""
    label: str
    requested_at: datetime


class MemoryRecord(Frozen):
    key: str
    value: Value
    type: FactType
    status: Status
    valid_from: date | None
    valid_to: date | None
    source: tuple[str, ...]
    confidence: float
    due: date | None = None
    derived_from: tuple[str, ...] = ()
    label: str = ""
    """Plain words from the evidence, such as "home loan". Not exported."""


# --- What the LLM returns. Flat on purpose: strict JSON schemas need every field present.


class WhenPhrase(Frozen):
    """A date as the user said it. Code turns it into a date; the model never does."""

    kind: Literal["none", "relative", "month", "date"]
    unit: Literal["day", "week", "month", "year"] | None
    n: int | None
    """Signed offset for `relative`: last week is -1 week."""
    day: int | None
    month: int | None
    year: int | None
    tense: Literal["past", "future"] | None


class DraftClaim(Frozen):
    family: Family
    subject: str
    op: Op
    value: Value | None
    when: WhenPhrase
    is_change: bool
    certainty: Literal["definite", "hedged", "question", "hypothetical"]
    sensitive: bool
    instruction: bool


class DraftClaims(Frozen):
    claims: list[DraftClaim]


class PeriodSpec(Frozen):
    """A period as the user said it. Code turns it into two dates."""

    kind: Literal["all", "month", "month_range", "relative_month", "last_n_months", "day"]
    year: int | None
    month: int | None
    day: int | None
    end_year: int | None
    end_month: int | None
    n: int | None
    """0 is this month and -1 last month for `relative_month`. A count for `last_n_months`."""


class QueryName(StrEnum):
    SPEND = "spend"
    TOP_CATEGORIES = "top_categories"
    TYPICAL_MONTH = "typical_month"
    BALANCE_ON = "balance_on"
    AVG_MONTH_END = "avg_month_end"
    LARGEST = "largest"
    FIND_TRANSACTIONS = "find_transactions"
    AVG_PAYMENT = "avg_payment"
    ANNUAL_COST = "annual_cost"
    SHARE_OF_INCOME = "share_of_income"
    INCOME_CHANGE = "income_change"
    WHAT_IF = "what_if"
    SAVING_NEEDED = "saving_needed"
    RECALL = "recall"


class QueryCall(Frozen):
    fn: QueryName
    category: Category | None
    key: str | None
    period: PeriodSpec | None
    direction: Literal["debit", "credit"] | None
    text: str | None
    amount: float | None
    one_off: float | None
    n: int | None


class Plan(Frozen):
    intent: Literal["question", "statement", "forget", "investment_advice", "chat"]
    forget_topic: str | None
    calls: list[QueryCall]


class Reply(Frozen):
    reply: str


class PayeeCategory(Frozen):
    payee: str
    category: Category


class PayeeCategories(Frozen):
    items: list[PayeeCategory]
