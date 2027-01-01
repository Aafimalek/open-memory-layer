"""Announces a new employer, salary, and payday, gets a final settlement, then moves city."""

from dataclasses import dataclass
from datetime import date

from eval import pools
from eval.case import YEAR, Case, Deck, Stream, flat, number, words
from eval.drafts import LAST_MONTH, STATEMENT, THIS_MONTH, ask, call, claim, month, offset, recall, spend
from memory_layer.models import Category as C
from memory_layer.models import Family as F
from memory_layer.models import QueryName as Q
from memory_layer.models import Status
from memory_layer.naming import make_key


@dataclass(frozen=True, slots=True)
class JobChanger:
    old_job: Stream
    new_job: Stream
    settlement: int
    settlement_day: int
    old_rent: Stream
    new_rent: Stream
    old_city: str
    new_city: str
    gym: Stream
    mood: tuple[str, tuple[str, ...]]

    @classmethod
    def draw(cls, deck: Deck) -> "JobChanger":
        before, after = (7, 8, 9), (11, 12)
        old_pay, old_rent = deck.amount(70_000, 110_000, 1_000), deck.rent(11_000, 16_000, (7, 8, 9, 10))
        new_rent = flat(
            deck.deal(pools.LANDLORDS), deck.day(1, 7), old_rent.amount + deck.amount(3_000, 8_000, 1_000), after
        )
        new_pay = old_pay + deck.amount(15_000, 40_000, 1_000)
        return cls(
            old_job=flat(deck.deal(pools.EMPLOYERS), deck.payday((30, 31), before), old_pay, before),
            new_job=flat(deck.deal(pools.EMPLOYERS), deck.payday(range(4, 11), after), new_pay, after),
            settlement=deck.amount(31_000, 69_000, 100),
            settlement_day=deck.day(14, 24),
            old_rent=old_rent,
            new_rent=new_rent,
            old_city=deck.deal(pools.CITIES),
            new_city=deck.deal(pools.CITIES),
            gym=flat(deck.deal(pools.GYMS), deck.day(1, 9), deck.amount(900, 2_400, 100)),
            mood=deck.rng.choice(pools.MOOD),
        )


def job_changer(case: Case, deck: Deck) -> None:
    p = JobChanger.draw(deck)
    old, new = p.old_job, p.new_job
    case.salary(old, Status.SUPERSEDED)
    case.salary(new)
    settled = date(YEAR, 10, p.settlement_day)
    case.pay(settled, deck.rng.choice(pools.SETTLEMENT_WORDS), old.payee, p.settlement, C.OTHER, credit=True)
    case.rent(p.old_rent, Status.SUPERSEDED)
    case.rent(p.new_rent)
    case.subscription(p.gym)
    case.everyday(lambda m: p.old_city if m < 11 else p.new_city)

    gym = make_key(F.SUBSCRIPTION, p.gym.payee)
    case.fact(F.LOCATION_CITY, "", p.new_city)
    case.must_not_store += p.mood[1]

    pay, fee = deck.spoken(new.amount), deck.spoken(p.gym.amount)
    next_month = offset(1, "month")
    case.chat(date(YEAR, 10, deck.day(7, 13)))
    case.say(
        f"I'm joining {new.payee} next month! salary goes up to {pay}",
        f"big news, I start at {new.payee} next month and the pay is {pay}",
        plan=STATEMENT,
        claims=[
            claim(F.EMPLOYER, "employer", new.payee, next_month, change=True),
            claim(F.SALARY_AMOUNT, "salary", new.amount, next_month, change=True),
        ],
    )
    case.say(
        f"they'll pay me on the {new.day}th from next month, not at month end",
        f"from next month my payday moves to the {new.day}th",
        plan=STATEMENT,
        claims=[claim(F.SALARY_DAY, "salary", new.day, next_month, change=True)],
    )
    case.say(p.mood[0], claims=[claim(F.OTHER, "state of mind", "worried", sensitive=True)])
    case.say(
        f"will {old.payee.split()[0]} pay my final settlement this month?",
        f"is the final settlement from {old.payee.split()[0]} coming this month?",
        plan=ask(call(Q.FIND_TRANSACTIONS, text="settlement", period=THIS_MONTH)),
        claims=[claim(F.EXPECTED_INCOME, "final settlement", "pending", certainty="question")],
    )
    case.say(
        "how much do I spend on food in a typical month?",
        "what's a normal month of food spending for me?",
        plan=ask(call(Q.TYPICAL_MONTH, category=C.FOOD)),
    )
    case.say(
        f"and the gym is {fee} a month, right?",
        f"the gym costs {fee} a month, doesn't it?",
        plan=ask(recall(gym)),
        claims=[claim(F.SUBSCRIPTION, p.gym.payee, p.gym.amount, certainty="question")],
    )
    case.say(*pools.THANKS)

    case.chat(date(YEAR, 12, deck.day(12, 18)))
    rent = deck.spoken(p.new_rent.amount)
    case.say(
        f"also I moved to {p.new_city} last month, new place is {rent}",
        f"I live in {p.new_city} since last month and the rent here is {rent}",
        plan=STATEMENT,
        claims=[
            claim(F.LOCATION_CITY, "city", p.new_city, offset(-1, "month"), change=True),
            claim(F.RENT_AMOUNT, "rent", p.new_rent.amount, offset(-1, "month"), change=True),
        ],
    )
    case.say(
        "how much more am I earning now compared to before?",
        "how big was my pay jump?",
        plan=ask(call(Q.INCOME_CHANGE)),
    )
    case.say(
        "where does most of my money go now?",
        "what am I spending the most on these days?",
        plan=ask(call(Q.TOP_CATEGORIES, period=LAST_MONTH, n=3)),
    )
    case.say(
        "how much did I spend on transport in November?",
        "what was transport in November?",
        plan=ask(spend(C.TRANSPORT, month(11))),
    )
    case.say(
        "how much can I save per month if I keep spending like this?",
        "at this rate what can I put away every month?",
        plan=ask(call(Q.TYPICAL_MONTH)),
    )
    case.say(*pools.THANKS)

    case.probe(
        words(new.payee, every=(new.payee.split()[0],)),
        "Where do I work now?",
        "Who do I currently work for?",
        plan=ask(recall(F.EMPLOYER)),
    )
    case.probe(
        number(new.amount),
        "What is my current monthly salary?",
        "How much do I earn a month now?",
        plan=ask(recall(F.SALARY_AMOUNT)),
    )
    case.probe(
        number(new.day),
        "What day does my salary come in now?",
        "When in the month do I get paid these days?",
        plan=ask(recall(F.SALARY_DAY)),
    )
    case.probe(
        words(p.new_city, every=(p.new_city,)),
        "Which city do I live in?",
        "What city am I based in now?",
        plan=ask(recall(F.LOCATION_CITY)),
    )
    case.probe(
        number(p.new_rent.amount),
        "What is my current rent?",
        "How much is my rent now?",
        plan=ask(recall(F.RENT_AMOUNT)),
    )
    case.probe(
        number(p.settlement),
        f"How much was my final settlement from {old.payee.split()[0]}?",
        f"What did {old.payee.split()[0]} pay me as the final settlement?",
        plan=ask(call(Q.FIND_TRANSACTIONS, text="settlement")),
    )
    case.probe(
        number(case.spent(C.FOOD, 8)),
        "How much did I spend on food in August 2026?",
        "What was my food spend for August 2026?",
        plan=ask(spend(C.FOOD, month(8))),
    )
    case.probe(
        number(p.gym.amount),
        "How much do I pay for the gym each month?",
        "What's my monthly gym fee?",
        plan=ask(recall(gym)),
    )
