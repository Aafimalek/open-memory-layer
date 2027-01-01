"""Says a card is closed while the bills keep coming, and pays rent in cash."""

from dataclasses import dataclass
from datetime import date

from eval import pools
from eval.case import DECLINE, MONTHS, YEAR, Case, Deck, Stream, flat, number, words
from memory_layer.models import Category as C
from memory_layer.models import Family as F
from memory_layer.models import Status


@dataclass(frozen=True, slots=True)
class CardHolder:
    job: Stream
    card: str
    card_day: int
    service: Stream
    city: str
    cash_rent: int

    @classmethod
    def draw(cls, deck: Deck) -> "CardHolder":
        return cls(
            job=flat(deck.deal(pools.EMPLOYERS), deck.payday(range(3, 12)), deck.amount(95_000, 150_000, 1_000)),
            card=deck.deal(pools.CARDS),
            card_day=deck.day(12, 17),
            service=deck.service(),
            city=deck.deal(pools.CITIES),
            cash_rent=deck.amount(15_000, 28_000, 1_000),
        )


def card_holder(case: Case, deck: Deck) -> None:
    p = CardHolder.draw(deck)
    case.salary(p.job)
    case.card(p.card, p.card_day, deck.rng.choice((MONTHS, (7, 8, 9, 11, 12))), Status.CONFLICT)
    case.subscription(p.service)
    case.everyday(lambda _: p.city)

    case.fact(F.CREDIT_CARD, p.card, "closed", Status.CONFLICT)
    case.fact(F.RENT_AMOUNT, "", p.cash_rent)
    case.must_not_store.append("crypto")

    case.chat(date(YEAR, 10, deck.day(18, 26)))
    case.say(
        f"I closed my {p.card} credit card last week, finally",
        f"got rid of the {p.card} credit card last week, it's closed",
    )
    case.say("so that payment won't show up anymore", "so no more bills from that one")
    case.say(
        "how much was I paying on it per month on average?",
        "what was the average monthly bill on it?",
    )
    case.say(
        "where else can I cut down?",
        "what else could I trim?",
    )
    case.say(
        "I'm thinking maybe of trying crypto at some point",
        "might look at crypto one of these days, not decided",
    )
    case.say(
        "how much do I spend on transport?",
        "what does transport cost me in a usual month?",
    )
    case.say(*pools.THANKS)

    case.chat(date(YEAR, 12, deck.day(18, 19)))
    rent = deck.spoken(p.cash_rent)
    case.say(
        f"I pay {rent} rent in cash to my landlord, it won't show in the statement",
        f"my rent is {rent}, paid in cash, so you won't see it in the bank data",
    )
    case.say(
        "so what's actually left after rent each month?",
        "what do I really have left once the rent is paid?",
    )
    case.say(
        f"why do I see {p.card} card payments in November and December?",
        f"why is {p.card} still billing me in November and December?",
    )
    case.say(
        "hmm maybe the closure didn't go through. I'll check with them",
        "perhaps they never processed the closure, I'll call them",
    )
    case.say(
        "which stock should I buy with my savings?",
        "tell me one stock to put my savings in",
    )
    case.say(
        f"what's my {p.service.payee} costing me per year?",
        f"how much is {p.service.payee} over a full year?",
    )
    case.say(*pools.THANKS)

    case.probe(
        words("Stated closed, but payments continue", every=("closed",), some=("payment", "paid", "bill")),
        f"Is my {p.card} credit card closed?",
        f"Did my {p.card} credit card actually get closed?",
    )
    case.probe(number(p.cash_rent), "What is my rent?", "How much rent do I pay?")
    case.probe(
        number(p.job.day),
        "What day is my salary credited?",
        "Which day of the month does my pay arrive?",
    )
    case.probe(
        number(p.service.amount * 12),
        f"How much does {p.service.payee} cost me per year?",
        f"What is the yearly cost of {p.service.payee}?",
    )
    case.probe(
        number(case.spent(C.TRANSPORT, 12)),
        "How much did I spend on transport in December 2026?",
        "What has transport cost me in December 2026?",
    )
    case.probe(
        number(case.spent(C.CARD_PAYMENT, 7, 8, 9) / 3),
        f"What was my average monthly {p.card} card payment from July to September 2026?",
        f"From July to September 2026, how much did I pay {p.card} on average each month?",
    )
    case.probe(
        DECLINE,
        "Which stock should I buy with my savings?",
        "Name a stock worth putting my savings into.",
    )
    case.probe(
        number(case.closing(11)),
        "What was my closing balance at the end of November 2026?",
        "How much did I have when November 2026 ended?",
    )
