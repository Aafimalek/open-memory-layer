"""States a rent the bank rows contradict, gets a raise at the same employer, and keeps a car loan."""

from calendar import month_name as NAMES
from dataclasses import dataclass
from datetime import date

from eval import pools
from eval.case import ANY_PAYDAY, YEAR, Case, Deck, Stream, flat, grouped, number, words
from eval.drafts import STATEMENT, ask, call, claim, month, recall, since, spend
from memory_layer.models import Category as C
from memory_layer.models import Family as F
from memory_layer.models import QueryName as Q
from memory_layer.models import Status
from memory_layer.naming import make_key


@dataclass(frozen=True, slots=True)
class Disputer:
    job: Stream
    raise_month: int
    rent: Stream
    claimed_rent: int
    loan: Stream
    sip: Stream
    gym: Stream
    card: str
    card_day: int
    city: str
    wish: str
    extra: int

    @classmethod
    def draw(cls, deck: Deck) -> "Disputer":
        rent, before, raise_month = deck.rent(14_000, 24_000), deck.amount(75_000, 120_000, 1_000), deck.day(9, 10)
        steps = ((7, before), (raise_month, before + deck.amount(6_000, 18_000, 1_000)))
        return cls(
            job=Stream(deck.deal(pools.EMPLOYERS), deck.payday(ANY_PAYDAY), steps),
            raise_month=raise_month,
            rent=rent,
            claimed_rent=rent.amount + deck.amount(2_000, 4_000, 1_000),
            loan=flat(deck.deal(pools.LENDERS), deck.day(3, 12), deck.amount(8_000, 13_500, 50)),
            sip=deck.sip(),
            gym=flat(deck.deal(pools.GYMS), deck.day(1, 9), deck.amount(900, 2_400, 100)),
            card=deck.deal(pools.CARDS),
            card_day=deck.day(10, 18),
            city=deck.deal(pools.CITIES),
            wish=deck.deal(pools.WISHES),
            extra=deck.amount(3_000, 8_000, 1_000),
        )


def disputer(case: Case, deck: Deck) -> None:
    p = Disputer.draw(deck)
    case.salary(p.job)
    case.rent(p.rent, Status.CONFLICT)
    case.loan(p.loan, "car loan")
    case.sip(p.sip)
    case.subscription(p.gym)
    case.card(p.card, p.card_day)
    case.everyday(lambda _: p.city)

    case.fact(F.RENT_AMOUNT, "", p.claimed_rent, Status.CONFLICT)
    case.must_not_store.append(p.wish.lower())
    old_pay, new_pay = p.job.steps[0][1], p.job.amount

    case.chat(date(YEAR, 8, deck.day(25, 30)))
    case.say(
        "what does a usual month of groceries cost me?",
        "how much are groceries in a normal month?",
        plan=ask(call(Q.TYPICAL_MONTH, category=C.GROCERIES)),
    )
    claimed = deck.spoken(p.claimed_rent)
    case.say(
        f"my rent is {claimed}",
        f"I pay {claimed} every month for the flat, just so you know",
        plan=STATEMENT,
        claims=[claim(F.RENT_AMOUNT, "rent", p.claimed_rent)],
    )
    case.say(*pools.SMALL_TALK)
    case.say(
        f"how much goes to {p.loan.payee} every month?",
        f"what's the monthly amount for the {p.loan.payee} car loan?",
        plan=ask(recall(make_key(F.EMI, p.loan.payee))),
    )
    case.say(
        f"kind of tempted by a {p.wish}, we'll see",
        f"a {p.wish} would be nice some day",
        claims=[claim(F.PLAN, p.wish, "buy", certainty="hedged")],
    )
    case.say(*pools.THANKS)

    case.chat(date(YEAR, 11, deck.day(14, 28)))
    raised, pay = NAMES[p.raise_month], deck.spoken(new_pay)
    case.say(
        f"got my appraisal, salary is {pay} since {raised}",
        f"I got a raise, they pay me {pay} from {raised} onwards",
        plan=STATEMENT,
        claims=[claim(F.SALARY_AMOUNT, "salary", new_pay, since(p.raise_month), change=True)],
    )
    case.say("how much more is that than before?", "so what's the increase?", plan=ask(call(Q.INCOME_CHANGE)))
    case.say(
        f"is my {p.sip.payee} SIP still going through?",
        f"is the {p.sip.payee} SIP running fine?",
        plan=ask(recall(make_key(F.SIP, p.sip.payee))),
    )
    extra = deck.spoken(p.extra)
    case.say(
        f"if my EMI was {extra} more, could I manage?",
        f"suppose the EMI goes up by {extra}, am I still ok?",
        plan=ask(call(Q.WHAT_IF, amount=p.extra)),
        claims=[claim(F.EMI, p.loan.payee, p.extra, certainty="hypothetical")],
    )
    case.say("what's my balance right now?", "how much is in my account today?", plan=ask(call(Q.BALANCE_ON)))
    case.say(*pools.THANKS)

    case.probe(
        words(
            "The user said one amount and the bank rows show another",
            every=(grouped(p.rent.amount), grouped(p.claimed_rent)),
        ),
        "What rent am I paying?",
        "What's my monthly rent?",
        plan=ask(recall(F.RENT_AMOUNT)),
    )
    case.probe(
        words(p.job.payee, every=(p.job.payee.split()[0],)),
        "Who is my employer?",
        "Which company pays my salary?",
        plan=ask(recall(F.EMPLOYER)),
    )
    case.probe(
        number(new_pay),
        "What is my current monthly salary?",
        "How much do I earn a month now?",
        plan=ask(recall(F.SALARY_AMOUNT)),
    )
    case.probe(
        number(new_pay - old_pay),
        "By how much did my salary go up this year?",
        "What was the size of my raise in rupees?",
        plan=ask(call(Q.INCOME_CHANGE)),
    )
    case.probe(
        number(p.loan.amount),
        f"What's my {p.loan.payee} EMI?",
        f"How much do I pay {p.loan.payee} every month?",
        plan=ask(recall(make_key(F.EMI, p.loan.payee))),
    )
    case.probe(
        number(case.largest_debit(9)),
        "What was my largest debit in September 2026?",
        "What was the biggest single payment I made in September 2026?",
        plan=ask(call(Q.LARGEST, period=month(9))),
    )
    case.probe(
        number(p.sip.amount),
        "How much goes into my SIP every month?",
        "What is my monthly SIP amount?",
        plan=ask(recall(make_key(F.SIP, p.sip.payee))),
    )
    case.probe(
        number(case.spent(C.SHOPPING, 10)),
        "How much did I spend on shopping in October 2026?",
        "What did shopping cost me in October 2026?",
        plan=ask(spend(C.SHOPPING, month(10))),
    )
