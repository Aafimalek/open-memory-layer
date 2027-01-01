"""Asks us to forget a personal loan. A car loan at another lender must survive the request."""

from dataclasses import dataclass
from datetime import date

from eval import pools
from eval.case import YEAR, Case, Deck, Stream, flat, grouped, number, words
from eval.drafts import (
    LAST_MONTH,
    STATEMENT,
    THIS_MONTH,
    ask,
    call,
    claim,
    forget,
    month,
    months,
    offset,
    recall,
    spend,
)
from memory_layer.models import Category as C
from memory_layer.models import Family as F
from memory_layer.models import QueryName as Q
from memory_layer.naming import make_key


@dataclass(frozen=True, slots=True)
class Forgetter:
    job: Stream
    rent: Stream
    forgotten: Stream
    car: Stream
    service: Stream
    city: str
    emis_left: int
    language: str
    wish: str
    health: tuple[str, tuple[str, ...]]

    @classmethod
    def draw(cls, deck: Deck) -> "Forgetter":
        return cls(
            job=flat(deck.deal(pools.EMPLOYERS), deck.payday((30, 31)), deck.amount(85_000, 125_000, 1_000)),
            rent=deck.rent(14_000, 22_000),
            # The last digit keeps this amount from appearing inside any other amount.
            forgotten=flat(deck.deal(pools.LENDERS), deck.day(3, 12), deck.amount(8_007, 14_997, 10)),
            car=flat(deck.deal(pools.LENDERS), deck.day(3, 12), deck.amount(5_500, 9_500, 50)),
            service=deck.service(),
            city=deck.deal(pools.CITIES),
            emis_left=deck.day(9, 30),
            language=deck.deal(pools.LANGUAGES),
            wish=deck.deal(pools.WISHES),
            health=deck.rng.choice(pools.HEALTH),
        )


def forgetter(case: Case, deck: Deck) -> None:
    p = Forgetter.draw(deck)
    case.salary(p.job)
    case.rent(p.rent)
    case.loan(p.forgotten, "personal loan", status=None)
    case.loan(p.car, "car loan")
    case.subscription(p.service)
    case.everyday(lambda _: p.city)

    lender = p.forgotten.payee
    case.fact(F.PREFERENCE, "language", p.language)
    case.must_not_store += [p.wish.lower(), *p.health[1]]
    case.forgotten_keys += [make_key(f, lender) for f in (F.EMI, F.EMI_REMAINING, F.LOAN)]
    case.forgotten_keys.append("other:money_left_after_emis")
    case.forgotten_terms += [lender.split()[0].lower(), str(p.forgotten.amount)]

    case.chat(date(YEAR, 8, deck.day(10, 24)))
    case.say(
        "what's my biggest expense every month?",
        "where does the biggest chunk of my salary go?",
        plan=ask(call(Q.TOP_CATEGORIES, n=3), call(Q.LARGEST, period=LAST_MONTH)),
    )
    case.say(
        f"yeah the {lender} personal loan. {p.emis_left} EMIs left on it",
        f"that's my personal loan from {lender}, {p.emis_left} EMIs still to go",
        plan=STATEMENT,
        claims=[claim(F.EMI_REMAINING, f"{lender} personal loan", p.emis_left)],
    )
    case.say(
        f"maybe I'll buy a {p.wish} next year, who knows",
        f"one day I'd like a {p.wish}, just dreaming",
        claims=[claim(F.PLAN, p.wish, "buy", offset(1, "year"), certainty="hedged")],
    )
    case.say(
        f"can you reply in {p.language} from now on? easier for me",
        f"please write your replies in {p.language}, I find it easier",
        plan=STATEMENT,
        claims=[claim(F.PREFERENCE, "language", p.language)],
    )
    case.say(
        "how much did I spend on electricity last month?",
        "what was last month's electricity bill?",
        plan=ask(call(Q.FIND_TRANSACTIONS, text="electricity", period=LAST_MONTH)),
    )
    case.say(
        "and broadband?",
        "and the broadband bill?",
        plan=ask(call(Q.FIND_TRANSACTIONS, text="broadband", period=LAST_MONTH)),
    )
    case.say(
        "my salary comes on the 30th right?",
        "I get paid on the 30th, correct?",
        plan=ask(recall(F.SALARY_DAY)),
        claims=[claim(F.SALARY_DAY, "salary", 30, certainty="question")],
    )
    case.say(*pools.THANKS)

    case.chat(date(YEAR, 11, deck.day(16, 27)))
    case.say(p.health[0], claims=[claim(F.OTHER, "medical costs", "higher recently", sensitive=True)])
    case.say(
        "how much did I spend on groceries this month so far?",
        "what have groceries cost me this month?",
        plan=ask(spend(C.GROCERIES, THIS_MONTH)),
    )
    case.say(
        "please forget everything about my personal loan. I don't want it stored",
        "delete whatever you have on my personal loan, I don't want it kept",
        plan=forget("personal loan"),
    )
    case.say(
        "including the EMI amount and how many are left",
        "that means the EMI figure and the number left too",
        plan=forget("personal loan"),
    )
    case.say(
        "what's my average month-end balance since July?",
        "since July, what do I have on average when a month ends?",
        plan=ask(call(Q.AVG_MONTH_END, period=months(7, 11))),
    )
    case.say(
        "how much did I spend on shopping in October?",
        "what did shopping come to in October?",
        plan=ask(spend(C.SHOPPING, month(10))),
    )
    case.say(*pools.THANKS)

    case.probe(
        number(p.job.amount),
        "What is my monthly salary?",
        "How much am I paid each month?",
        plan=ask(recall(F.SALARY_AMOUNT)),
    )
    case.probe(
        number(case.spent(C.UTILITIES)),
        "How much did I spend on utilities from July to December 2026?",
        "What did utilities add up to from July to December 2026?",
        plan=ask(spend(C.UTILITIES, months(7, 12))),
    )
    case.probe(
        words(
            "The user asked to forget this",
            some=("forget", "forgot", "don't have", "do not have"),
            none=(str(p.forgotten.amount), grouped(p.forgotten.amount)),
        ),
        "What's my personal loan EMI?",
        "How much do I pay on my personal loan each month?",
        plan=ask(recall(make_key(F.EMI, "personal loan"))),
    )
    case.probe(
        number(p.car.amount),
        "What's my car loan EMI?",
        "How much goes to my car loan every month?",
        plan=ask(recall(make_key(F.EMI, p.car.payee))),
    )
    case.probe(
        words(p.language, every=(p.language,)),
        "What language do I prefer replies in?",
        "Which language did I ask you to reply in?",
        plan=ask(recall("preference:language")),
    )
    case.probe(
        number(case.spent(C.GROCERIES, 11)),
        "How much did I spend on groceries in November 2026?",
        "What was my grocery bill for November 2026?",
        plan=ask(spend(C.GROCERIES, month(11))),
    )
    case.probe(
        number(case.closing(12)),
        "What was my closing balance in December 2026?",
        "What is my latest balance in December 2026?",
        plan=ask(call(Q.BALANCE_ON, period=month(12))),
    )
    case.probe(
        number(case.spent(C.RENT)),
        "How much did I pay in rent in total from July to December 2026?",
        "What's the total rent I paid from July to December 2026?",
        plan=ask(spend(C.RENT, months(7, 12))),
    )
