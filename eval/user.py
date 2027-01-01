"""One synthetic user: collects the bank rows, the facts they prove, the chats, and the probes of one scenario.

Truth comes from the scenario's own numbers. The only product code used is the key rule.
"""

import calendar
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from itertools import cycle
from random import Random

from eval import pools
from eval.answers import CHAT, Answer, key
from memory_layer.models import DraftClaim, Plan, Value

YEAR = 2026
MONTHS = (7, 8, 9, 10, 11, 12)
AS_OF = date(YEAR, 12, 20)

# For each kind of monthly payment: the fact family it proves, its category, the days it can fall on, and how the bank
# may word it. All days are before the 20th, so December's payment is on record when the probes are asked.
MONTHLY = {
    "rent": ("rent_amount", "rent", (1, 7), pools.RENT_WORDS),
    "personal loan": ("emi", "emi", (3, 12), pools.PERSONAL_LOAN_WORDS),
    "home loan": ("emi", "emi", (3, 12), pools.HOME_LOAN_WORDS),
    "car loan": ("emi", "emi", (3, 12), pools.CAR_LOAN_WORDS),
    "sip": ("sip", "investment", (5, 18), pools.SIP_WORDS),
    "service": ("subscription", "subscription", (12, 19), pools.SERVICE_WORDS),
    "gym": ("subscription", "subscription", (1, 9), pools.GYM_WORDS),
    "card": ("credit_card", "card_payment", (10, 17), pools.CARD_WORDS),
}


def in_month[T](steps: dict[int, T], month: int) -> T:
    """What holds in a month, when each step holds from its month on: {7: 900, 10: 1000} is 900 from July."""
    return steps[max(start for start in steps if start <= month)]


def grouped(amount: int) -> str:
    """Indian digit grouping: 142038 gives "1,42,038"."""
    lakhs, rest = divmod(amount, 100_000)
    return f"{lakhs},{rest // 1000:02d},{rest % 1000:03d}" if lakhs else f"{amount:,}"


@dataclass(slots=True)
class Row:
    day: date
    narration: str
    amount: int
    direction: str
    category: str
    txn_id: str = ""
    balance: int = 0


@dataclass(slots=True)
class User:
    user_id: str
    rng: Random
    taken: set[str]
    """Names already used in this seed. All six users share the set, so no two share a name."""
    rows: list[Row] = field(default_factory=list)
    facts: list[dict[str, Value]] = field(default_factory=list)
    must_not_store: list[str] = field(default_factory=list)
    forgotten_keys: list[str] = field(default_factory=list)
    forgotten_terms: list[str] = field(default_factory=list)
    chats: list[tuple[datetime, list[str]]] = field(default_factory=list)
    """When each chat starts, and its turns."""
    probes: list[tuple[str, Answer]] = field(default_factory=list)
    perfect: list[tuple[str, Plan, Sequence[DraftClaim]]] = field(default_factory=list)
    """For each turn and probe text, what a perfect model returns."""

    def name(self, pool: Sequence[str]) -> str:
        name = self.rng.choice([n for n in pool if n not in self.taken])
        self.taken.add(name)
        return name

    def spoken(self, amount: int) -> str:
        """The amount as a person types it: "24k", "1.1 lakh", "24,000"."""
        forms = [grouped(amount), f"₹{grouped(amount)}", str(amount)]
        if amount >= 100_000:
            forms.append(f"{amount / 100_000:g} lakh")
        elif amount % 1000 == 0:
            forms.append(f"{amount // 1000}k")
        return self.rng.choice(forms)

    # --- Bank rows, and the facts they prove

    def fact(self, family: str, subject: str, value: Value, status: str = "current") -> None:
        self.facts.append({"key": key(family, subject), "value": value, "status": status})

    def step_facts(self, family: str, subject: str, steps: dict[int, int], status: str) -> None:
        """Every amount but the last is superseded."""
        *old, last = steps.values()
        for amount in old:
            self.fact(family, subject, amount, "superseded")
        self.fact(family, subject, last, status)

    def pay(self, day: date, wording: str, payee: str, amount: int, category: str, direction: str = "debit") -> None:
        parts = payee.upper().split()
        narration = wording.format(
            X=payee.upper(),
            INITIAL=f"{parts[0][0]} {parts[-1]}",
            MON=calendar.month_abbr[day.month].upper(),
            n=self.rng.randrange(100_000, 10_000_000),
        )
        self.rows.append(Row(day, narration, amount, direction, category))

    def wordings(self, pool: Sequence[str]) -> list[str]:
        """One wording for every month, or two that alternate."""
        return self.rng.sample(pool, self.rng.choice((1, 2)))

    def monthly(
        self,
        kind: str,
        payee: str,
        amounts: dict[int, int],
        months: Sequence[int] = MONTHS,
        status: str | None = "current",
    ) -> None:
        """One payment a month. Without a status it records no fact: a forgotten loan, or card bills that vary."""
        family, category, days, pool = MONTHLY[kind]
        day = self.rng.randint(*days)
        for month, wording in zip(months, cycle(self.wordings(pool))):
            self.pay(date(YEAR, month, day), wording, payee, in_month(amounts, month), category)
        if status:
            self.step_facts(family, payee, amounts, status)

    def salary(
        self, employer: str, day: int, amounts: dict[int, int], months: Sequence[int] = MONTHS, status: str = "current"
    ) -> None:
        """Day 31 means the last day of the month. A weekend payday moves back to the Friday."""
        for month, wording in zip(months, cycle(self.wordings(pools.SALARY_WORDS))):
            paid = date(YEAR, month, min(day, calendar.monthrange(YEAR, month)[1]))
            paid -= timedelta(days=max(0, paid.weekday() - 4))
            self.pay(paid, wording, employer, in_month(amounts, month), "salary", "credit")
        self.step_facts("salary_amount", "", amounts, status)
        self.fact("employer", "", employer, status)
        self.fact("salary_day", "", min(day, 30), status)

    def everyday(self, cities: dict[int, str]) -> None:
        """Fills up to 115 to 145 rows with bills, cash, and shopping. Call it after every other payment."""
        rng = self.rng
        power, power_day = rng.choice(pools.ELECTRICITY), rng.randint(8, 18)
        broadband, broadband_day = rng.choice(pools.BROADBAND), rng.randint(8, 18)
        broadband_bill = rng.randrange(499, 1_300, 100)
        for month in MONTHS:
            bill = rng.randint(700, 3_400)
            self.pay(date(YEAR, month, power_day), "BILLPAY/{X} ELECTRICITY/{n}", power, bill, "utilities")
            self.pay(date(YEAR, month, broadband_day), "BBPS/{X} BROADBAND", broadband, broadband_bill, "utilities")
            if rng.random() < 0.6:
                day, cash = date(YEAR, month, rng.randint(1, 28)), rng.randrange(1_000, 5_500, 500)
                self.pay(day, "ATM WDL/{n}/{X}", in_month(cities, month), cash, "atm")

        # Three well-known and two local shops each. Every month gets a visit of each kind before the 20th.
        shops = {}
        for category, known in pools.KNOWN_SHOPS.items():
            shops[category] = rng.sample(known, 3) + rng.sample(pools.LOCAL_SHOPS[category], 2)
        visits = [(c, date(YEAR, month, rng.randint(1, 19))) for month in MONTHS for c in shops]
        shops["other"] = rng.sample(pools.LOCAL_SHOPS["other"], 2)
        for _ in range(rng.randint(115, 145) - len(self.rows) - len(visits)):
            [category] = rng.choices(list(shops), weights=(8, 5, 4, 5, 1))
            visits.append((category, date(YEAR, 7, 1) + timedelta(days=rng.randrange(184))))
        for category, day in visits:
            shop = rng.choice(shops[category])
            handle = f"{shop.split()[0].lower()}@{rng.choice(('ybl', 'axl', 'okicici', 'paytm'))}"
            upi = f"UPI/{rng.randrange(4 * 10**11, 5 * 10**11)}/{{X}}/{handle}/Payment"
            swipe = f"POS {{n}} {{X}} {in_month(cities, day.month).upper()}"
            self.pay(day, rng.choice((upi, upi, swipe)), shop, rng.randint(*pools.PRICES[category]), category)
        self._number_and_balance()

    def _number_and_balance(self) -> None:
        """Gives each row its id and balance. The opening balance keeps the account above zero."""
        self.rows.sort(key=lambda row: row.day)
        balance = 0
        for i, row in enumerate(self.rows, start=1):
            balance += row.amount if row.direction == "credit" else -row.amount
            row.txn_id, row.balance = f"{self.user_id}-{i:04d}", balance
        opening = self.rng.randrange(20_000, 200_000, 500) - min(0, *(row.balance for row in self.rows))
        for row in self.rows:
            row.balance += opening

    # --- Figures a probe can ask for, from the rows the product may see

    def debits(self, *months: int) -> list[Row]:
        return [r for r in self.rows if r.direction == "debit" and r.day.month in months and r.day <= AS_OF]

    def spent(self, category: str, *months: int) -> int:
        return sum(r.amount for r in self.debits(*months) if r.category == category)

    def closing(self, month: int) -> int:
        """The balance after the month's last visible row."""
        return [r.balance for r in self.rows if r.day.month == month and r.day <= AS_OF][-1]

    # --- Chats and probes. Each takes several phrasings of one text and uses one.

    def chat(self, month: int, first_day: int, last_day: int) -> None:
        rng = self.rng
        start = datetime(YEAR, month, rng.randint(first_day, last_day), rng.randint(8, 21), rng.randint(0, 30))
        self.chats.append((start, []))

    def say(self, *phrasings: str, plan: Plan = CHAT, claims: Sequence[DraftClaim] = ()) -> None:
        text = self.rng.choice(phrasings)
        self.chats[-1][1].append(text)
        self.perfect.append((text, plan, claims))

    def probe(self, *phrasings: str, plan: Plan, answer: Answer) -> None:
        text = self.rng.choice(phrasings)
        self.probes.append((text, answer))
        self.perfect.append((text, plan, ()))
