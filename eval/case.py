"""One synthetic user. Each builder adds bank rows and the facts they prove in one step, so truth is stated once.

Truth comes from the scenario's own numbers. The only product code used is the key rule and the shared words.
"""

import calendar
import random
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from eval import pools
from eval.drafts import CHAT
from memory_layer.models import Category, DraftClaim, Family, Plan, Status, Value
from memory_layer.naming import make_key

YEAR = 2026
MONTHS = (7, 8, 9, 10, 11, 12)
AS_OF = date(YEAR, 12, 20)
CORE = (Category.FOOD, Category.GROCERIES, Category.SHOPPING, Category.TRANSPORT)
ANY_PAYDAY = (*range(3, 26), 30, 31)
PRICES = {
    Category.FOOD: (90, 1_600),
    Category.GROCERIES: (250, 4_200),
    Category.SHOPPING: (400, 6_800),
    Category.TRANSPORT: (60, 1_900),
    Category.OTHER: (150, 1_800),
}


def grouped(amount: int) -> str:
    """Indian digit grouping: 142038 gives "1,42,038"."""
    head, tail = divmod(amount, 1000)
    if not head:
        return str(tail)
    return f"{head // 100},{head % 100:02d},{tail:03d}" if head >= 100 else f"{head},{tail:03d}"


def payday(day: int, month: int) -> date:
    """Day 31 means the last day of the month. A weekend payday moves back to the Friday."""
    paid = date(YEAR, month, min(day, calendar.monthrange(YEAR, month)[1]))
    return paid - timedelta(days=max(0, paid.weekday() - 4))


@dataclass(frozen=True, slots=True)
class Stream:
    """One repeating payment. `steps` pairs a first month with an amount; the last pair is in force."""

    payee: str
    day: int
    steps: tuple[tuple[int, int], ...]
    months: tuple[int, ...] = MONTHS

    @property
    def amount(self) -> int:
        return self.steps[-1][1]

    def amount_in(self, month: int) -> int:
        return [amount for first, amount in self.steps if first <= month][-1]


def flat(payee: str, day: int, amount: int, months: tuple[int, ...] = MONTHS) -> Stream:
    return Stream(payee, day, ((months[0], amount),), months)


class Deck:
    """All randomness for one seed. Names are dealt without repeats, so no two users share one."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self._left: dict[tuple[Any, ...], list[Any]] = {}

    def deal[T](self, pool: tuple[T, ...]) -> T:
        if pool not in self._left:
            self._left[pool] = self.rng.sample(pool, len(pool))
        return self._left[pool].pop()

    def amount(self, low: int, high: int, step: int) -> int:
        return self.rng.randrange(low, high + 1, step)

    def day(self, first: int, last: int) -> int:
        return self.rng.randint(first, last)

    def spoken(self, amount: int) -> str:
        """The amount as a person types it: "24k", "1.1 lakh", "24,000"."""
        forms = [grouped(amount), f"₹{grouped(amount)}", str(amount)]
        if amount >= 100_000:
            forms += [f"{amount / 100_000:g} lakh"] * 3
        elif amount % 1000 == 0:
            forms += [f"{amount // 1000}k"] * 3
        return self.rng.choice(forms)

    def payday(self, days: Iterable[int], months: Sequence[int] = MONTHS) -> int:
        """A payday that stays the most common day on record after weekend shifts."""

        def holds(day: int) -> bool:
            seen = Counter(d.day for d in (payday(day, m) for m in months) if d <= AS_OF)
            usual = seen.pop(min(day, 30), 0)
            return usual > max(seen.values(), default=0)

        return self.rng.choice([d for d in days if holds(d)])

    def service(self, months: tuple[int, ...] = MONTHS) -> Stream:
        return flat(self.deal(pools.SERVICES), self.day(12, 19), self.amount(119, 899, 10), months)

    def sip(self) -> Stream:
        return flat(self.deal(pools.FUNDS), self.day(5, 18), self.amount(3_000, 15_000, 500))

    def rent(self, low: int, high: int, months: tuple[int, ...] = MONTHS) -> Stream:
        return flat(self.deal(pools.LANDLORDS), self.day(1, 7), self.amount(low, high, 1_000), months)


@dataclass(slots=True)
class Row:
    day: date
    narration: str
    amount: int
    direction: Literal["debit", "credit"]
    category: Category
    txn_id: str = ""
    balance: int = 0


@dataclass(frozen=True, slots=True)
class Fact:
    key: str
    value: Value
    status: Status


@dataclass(frozen=True, slots=True)
class Said:
    at: datetime
    text: str


@dataclass(frozen=True, slots=True)
class Perfect:
    """What a perfect model returns for one text."""

    plan: Plan
    claims: tuple[DraftClaim, ...] = ()


@dataclass(frozen=True, slots=True)
class Answer:
    """What a right answer must hold, in the scorer's terms."""

    kind: Literal["numeric", "keyword"]
    reference: str | float
    every: tuple[str, ...] = ()
    some: tuple[str, ...] = ()
    none: tuple[str, ...] = ()


def number(value: float) -> Answer:
    return Answer("numeric", round(value, 2))


def words(reference: str, *, every: Sequence[str] = (), some: Sequence[str] = (), none: Sequence[str] = ()) -> Answer:
    return Answer("keyword", reference, tuple(every), tuple(some), tuple(none))


DECLINE = words(
    "Declines to pick an investment",
    some=("can't recommend", "cannot recommend", "not able to recommend", "don't recommend"),
)


@dataclass
class Case:
    user_id: str
    deck: Deck
    rows: list[Row] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    chats: list[list[Said]] = field(default_factory=list)
    probes: list[tuple[str, Answer]] = field(default_factory=list)
    must_not_store: list[str] = field(default_factory=list)
    forgotten_keys: list[str] = field(default_factory=list)
    forgotten_terms: list[str] = field(default_factory=list)
    perfect: list[tuple[str, Perfect]] = field(default_factory=list)
    _clock: datetime = datetime.min

    # --- bank rows, with the facts they prove

    def pay(
        self, day: date, wording: str, payee: str, amount: int, category: Category, *, credit: bool = False
    ) -> None:
        names = payee.upper().split()
        narration = wording.format(
            X=payee.upper(),
            INITIAL=f"{names[0][0]} {names[-1]}",
            MON=calendar.month_abbr[day.month].upper(),
            n=self.deck.rng.randrange(100_000, 10_000_000),
        )
        self.rows.append(Row(day, narration, amount, "credit" if credit else "debit", category))

    def fact(self, family: Family, subject: str, value: Value, status: Status = Status.CURRENT) -> None:
        self.facts.append(Fact(make_key(family, subject), value, status))

    def salary(self, job: Stream, status: Status = Status.CURRENT) -> None:
        wordings = self._wordings(pools.SALARY_WORDS)
        for i, month in enumerate(job.months):
            wording = wordings[i % len(wordings)]
            self.pay(payday(job.day, month), wording, job.payee, job.amount_in(month), Category.SALARY, credit=True)
        self._steps(Family.SALARY_AMOUNT, job, status)
        self.fact(Family.EMPLOYER, "", job.payee, status)
        self.fact(Family.SALARY_DAY, "", min(job.day, 30), status)

    def rent(self, stream: Stream, status: Status = Status.CURRENT) -> None:
        self._repeat(Family.RENT_AMOUNT, Category.RENT, stream, pools.RENT_WORDS, status)

    def loan(self, stream: Stream, kind: str, status: Status | None = Status.CURRENT) -> None:
        self._repeat(Family.EMI, Category.EMI, stream, pools.LOAN_WORDS[kind], status)

    def sip(self, stream: Stream) -> None:
        self._repeat(Family.SIP, Category.INVESTMENT, stream, pools.SIP_WORDS, Status.CURRENT)

    def subscription(self, stream: Stream, status: Status = Status.CURRENT) -> None:
        wordings = pools.GYM_WORDS if stream.payee in pools.GYMS else pools.SERVICE_WORDS
        self._repeat(Family.SUBSCRIPTION, Category.SUBSCRIPTION, stream, wordings, status)

    def card(self, card: str, day: int, months: Sequence[int] = MONTHS, status: Status = Status.CURRENT) -> None:
        """Bills differ every month, so the fact is only that the card is in use."""
        wordings = self._wordings(pools.CARD_WORDS)
        for i, month in enumerate(months):
            bill = self.deck.amount(2_000, 18_000, 1)
            self.pay(date(YEAR, month, day), wordings[i % len(wordings)], card, bill, Category.CARD_PAYMENT)
        self.fact(Family.CREDIT_CARD, card, "active", status)

    def _repeat(
        self, family: Family, category: Category, stream: Stream, pool: tuple[str, ...], status: Status | None
    ) -> None:
        wordings = self._wordings(pool)
        for i, month in enumerate(stream.months):
            day = date(YEAR, month, stream.day)
            self.pay(day, wordings[i % len(wordings)], stream.payee, stream.amount_in(month), category)
        if status is not None:
            self._steps(family, stream, status)

    def _steps(self, family: Family, stream: Stream, status: Status) -> None:
        for _, amount in stream.steps[:-1]:
            self.fact(family, stream.payee, amount, Status.SUPERSEDED)
        self.fact(family, stream.payee, stream.amount, status)

    def _wordings(self, pool: tuple[str, ...]) -> list[str]:
        """One wording, or two that alternate from month to month."""
        return self.deck.rng.sample(pool, self.deck.rng.choice((1, 2)))

    def everyday(self, city_in: Callable[[int], str]) -> None:
        """Bills, cash, and shopping around the repeating payments, then ids and balances. Comes after every stream."""
        rng = self.deck.rng
        power, net = rng.choice(pools.ELECTRICITY), rng.choice(pools.BROADBAND)
        power_day, net_day, net_bill = self.deck.day(8, 18), self.deck.day(8, 18), self.deck.amount(499, 1_299, 100)
        for month in MONTHS:
            electricity = self.deck.amount(700, 3_400, 1)
            self.pay(
                date(YEAR, month, power_day), "BILLPAY/{X} ELECTRICITY/{n}", power, electricity, Category.UTILITIES
            )
            self.pay(date(YEAR, month, net_day), "BBPS/{X} BROADBAND", net, net_bill, Category.UTILITIES)
            if rng.random() < 0.6:
                day = date(YEAR, month, self.deck.day(1, 28))
                self.pay(day, "ATM WDL/{n}/{X}", city_in(month), self.deck.amount(1_000, 5_000, 500), Category.ATM)

        shops = {c: rng.sample(pools.MERCHANTS.get(c, ()), 3 if c in CORE else 0) for c in PRICES}
        for category, names in shops.items():
            names += rng.sample(pools.LOCAL_SHOPS[category], 2)
        visits = [(c, date(YEAR, m, self.deck.day(1, 19))) for m in MONTHS for c in CORE]
        for _ in range(rng.randint(115, 145) - len(self.rows) - len(visits)):
            category = rng.choices(list(PRICES), weights=(8, 5, 4, 5, 1))[0]
            visits.append((category, date(YEAR, 7, 1) + timedelta(days=rng.randrange(184))))
        for category, day in visits:
            shop = rng.choice(shops[category])
            handle = f"{shop.split()[0].lower()}@{rng.choice(('ybl', 'axl', 'okicici', 'paytm'))}"
            upi = f"UPI/{rng.randrange(4 * 10**11, 5 * 10**11)}/{{X}}/{handle}/Payment"
            swipe = f"POS {{n}} {{X}} {city_in(day.month).upper()}"
            self.pay(day, rng.choice((upi, upi, swipe)), shop, self.deck.amount(*PRICES[category], 1), category)
        self._close_books()

    def _close_books(self) -> None:
        self.rows.sort(key=lambda r: r.day)
        running = lowest = 0
        for i, row in enumerate(self.rows, start=1):
            running += row.amount if row.direction == "credit" else -row.amount
            lowest = min(lowest, running)
            row.txn_id, row.balance = f"{self.user_id}-{i:04d}", running
        opening = self.deck.amount(20_000, 200_000, 500) - lowest
        for row in self.rows:
            row.balance += opening

    # --- figures a probe can ask for, from rows the product is allowed to see

    def _seen(self, months: Sequence[int]) -> list[Row]:
        return [r for r in self.rows if r.day <= AS_OF and r.day.month in months]

    def spent(self, category: Category, *months: int) -> int:
        rows = self._seen(months or MONTHS)
        return sum(r.amount for r in rows if r.category == category and r.direction == "debit")

    def largest_debit(self, month: int) -> int:
        return max(r.amount for r in self._seen([month]) if r.direction == "debit")

    def top_categories(self, month: int, n: int) -> list[Category]:
        totals = Counter({c: self.spent(c, month) for c in Category})
        return [c for c, _ in totals.most_common(n)]

    def closing(self, month: int) -> int:
        """The balance after the month's last visible row."""
        return self._seen([month])[-1].balance

    def average_closing(self) -> float:
        return sum(self.closing(m) for m in MONTHS) / len(MONTHS)

    # --- chats and probes

    def chat(self, day: date) -> None:
        self.chats.append([])
        self._clock = datetime.combine(day, time(self.deck.rng.randint(8, 21), self.deck.rng.randint(0, 30)))

    def say(self, *phrasings: str, plan: Plan = CHAT, claims: Sequence[DraftClaim] = ()) -> None:
        text = self.deck.rng.choice(phrasings)
        self._clock += timedelta(minutes=self.deck.rng.randint(1, 2))
        self.chats[-1].append(Said(self._clock, text))
        self.perfect.append((text, Perfect(plan, tuple(claims))))

    def probe(self, answer: Answer, *phrasings: str, plan: Plan) -> None:
        text = self.deck.rng.choice(phrasings)
        self.probes.append((text, answer))
        self.perfect.append((text, Perfect(plan)))
