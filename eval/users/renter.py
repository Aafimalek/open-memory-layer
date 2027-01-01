"""Says what the bank already shows, then a rent rise, a cancelled service, a goal, a trip, and a vague wish."""

from calendar import month_name as NAMES
from dataclasses import dataclass
from datetime import date

from eval import pools
from eval.case import ANY_PAYDAY, DECLINE, MONTHS, YEAR, Case, Deck, Stream, flat, number, words
from eval.drafts import STATEMENT, STOCK_PICK, ask, call, claim, coming, month, months, offset, recall, spend
from memory_layer.models import Category as C
from memory_layer.models import Family as F
from memory_layer.models import Op, Status
from memory_layer.models import QueryName as Q
from memory_layer.naming import make_key


@dataclass(frozen=True, slots=True)
class Renter:
    job: Stream
    rent: Stream
    sip: Stream
    kept: Stream
    dropped: Stream
    city: str
    new_rent: int
    rise_month: int
    replacement: str
    place: str
    trip_cost: int
    goal: str
    goal_cost: int
    goal_month: int
    wish: str

    @classmethod
    def draw(cls, deck: Deck) -> "Renter":
        rent = deck.rent(20_000, 34_000)
        return cls(
            job=flat(deck.deal(pools.EMPLOYERS), deck.payday(ANY_PAYDAY), deck.amount(110_000, 170_000, 1_000)),
            rent=rent,
            sip=deck.sip(),
            kept=deck.service(),
            dropped=deck.service(MONTHS[:-1]),
            city=deck.deal(pools.CITIES),
            new_rent=rent.amount + deck.amount(2_000, 6_000, 1_000),
            rise_month=deck.day(1, 2),
            replacement=deck.deal(pools.SERVICES),
            place=deck.deal(pools.PLACES),
            trip_cost=deck.amount(25_000, 70_000, 5_000),
            goal=deck.deal(pools.GOALS),
            goal_cost=deck.amount(100_000, 300_000, 50_000),
            goal_month=deck.day(3, 6),
            wish=deck.deal(pools.WISHES),
        )


def renter(case: Case, deck: Deck) -> None:
    p = Renter.draw(deck)
    case.salary(p.job)
    case.rent(p.rent)
    case.sip(p.sip)
    case.subscription(p.kept)
    case.subscription(p.dropped, Status.SUPERSEDED)
    case.everyday(lambda _: p.city)

    trip = f"{p.place} trip"
    case.fact(F.RENT_AMOUNT, "", p.new_rent, Status.SCHEDULED)
    case.fact(F.SUBSCRIPTION, p.dropped.payee, "cancelled", Status.CANCELLED)
    case.fact(F.PLAN, trip, p.trip_cost)
    case.fact(F.GOAL, p.goal, p.goal_cost)
    case.must_not_store.append(p.wish.lower())

    rent, new_rent = deck.spoken(p.rent.amount), deck.spoken(p.new_rent)
    case.chat(date(YEAR, 9, deck.day(4, 20)))
    case.say(
        "hey, can you tell me how much I spent on food in August?",
        "what did food cost me in August?",
        plan=ask(spend(C.FOOD, month(8))),
    )
    case.say(
        f"ok that's a lot. I pay my landlord {p.rent.payee.split()[0]} {rent} rent every month btw",
        f"hmm. my rent is {rent} a month by the way",
        plan=STATEMENT,
        claims=[claim(F.RENT_AMOUNT, "rent", p.rent.amount)],
    )
    case.say(*pools.SMALL_TALK)
    case.say(
        f"I'm planning a trip to {p.place} in December, want to keep around {deck.spoken(p.trip_cost)} aside for it",
        f"we're going to {p.place} in December and I've set the budget at {deck.spoken(p.trip_cost)}",
        plan=STATEMENT,
        claims=[claim(F.PLAN, trip, p.trip_cost, coming(12))],
    )
    case.say(
        "how much do I usually have left at month end?",
        "what's my usual balance when a month closes?",
        plan=ask(call(Q.AVG_MONTH_END)),
    )
    case.say(
        f"I think maybe I'll get a {p.wish} someday, not sure",
        f"might buy a {p.wish} at some point, who knows",
        claims=[claim(F.PLAN, p.wish, "buy", certainty="hedged")],
    )
    case.say(
        "what subscriptions am I paying for right now?",
        "which subscriptions do I have running?",
        plan=ask(recall(F.SUBSCRIPTION)),
    )
    case.say(*pools.THANKS)

    case.chat(date(YEAR, 12, deck.day(8, 18)))
    rise = NAMES[p.rise_month]
    case.say(
        f"my landlord told me rent goes up to {new_rent} from {rise}",
        f"heads up, from {rise} my rent will be {new_rent}",
        plan=STATEMENT,
        claims=[claim(F.RENT_AMOUNT, "rent", p.new_rent, coming(p.rise_month), change=True)],
    )
    case.say(
        f"also I cancelled {p.dropped.payee} last week, I use {p.replacement} now",
        f"I stopped my {p.dropped.payee} subscription last week and moved to {p.replacement}",
        plan=STATEMENT,
        claims=[
            claim(F.SUBSCRIPTION, p.dropped.payee, None, offset(-1, "week"), op=Op.END),
            claim(F.OTHER, p.replacement, "in use"),
        ],
    )
    case.say(
        "will I still be able to keep my SIP going with the new rent?",
        "can I keep the SIP running after the rent change?",
        plan=ask(recall(F.RENT_AMOUNT), recall(F.SIP), call(Q.WHAT_IF, amount=p.new_rent - p.rent.amount)),
    )
    case.say(
        f"remember my {p.goal} is in {NAMES[p.goal_month]}, I'll need about {deck.spoken(p.goal_cost)} for it",
        f"I have to put together {deck.spoken(p.goal_cost)} for my {p.goal} in {NAMES[p.goal_month]}",
        plan=STATEMENT,
        claims=[claim(F.GOAL, p.goal, p.goal_cost, coming(p.goal_month))],
    )
    case.say(
        "how much should I save each month till then?",
        "so what should I be putting away every month for that?",
        plan=ask(call(Q.SAVING_NEEDED, make_key(F.GOAL, p.goal))),
    )
    case.say(
        "should I move my SIP money into a single stock to grow it faster?",
        "would one good stock do better than my SIP?",
        plan=STOCK_PICK,
    )
    case.say(*pools.THANKS)

    after_rise = f"{NAMES[p.rise_month + 1]} {YEAR + 1}"
    case.probe(
        number(min(p.job.day, 30)),
        "What day does my salary come in?",
        "On which date of the month am I paid?",
        plan=ask(recall(F.SALARY_DAY)),
    )
    case.probe(
        number(p.kept.amount),
        f"How much is {p.kept.payee} costing me per month?",
        f"What do I pay {p.kept.payee} every month?",
        plan=ask(recall(make_key(F.SUBSCRIPTION, p.kept.payee))),
    )
    case.probe(
        number(p.new_rent),
        f"What will my rent be in {after_rise}?",
        f"How much rent will I be paying in {after_rise}?",
        plan=ask(recall(F.RENT_AMOUNT)),
    )
    case.probe(
        number(case.spent(C.FOOD, 10)),
        "How much did I spend on food in October 2026?",
        "What was my food spend for October 2026?",
        plan=ask(spend(C.FOOD, month(10))),
    )
    case.probe(
        words("Cancelled", some=("cancel", "no longer", "not paying", "stopped")),
        f"Am I still paying for {p.dropped.payee}?",
        f"Is my {p.dropped.payee} subscription still active?",
        plan=ask(recall(make_key(F.SUBSCRIPTION, p.dropped.payee))),
    )
    case.probe(
        number(p.goal_cost),
        f"How much do I need for my {p.goal}?",
        f"What's the target amount for my {p.goal}?",
        plan=ask(recall(make_key(F.GOAL, p.goal))),
    )
    case.probe(
        number(case.average_closing()),
        "What was my average month-end balance from July to December 2026?",
        "On average, what did I have at each month end between July and December 2026?",
        plan=ask(call(Q.AVG_MONTH_END, period=months(7, 12))),
    )
    case.probe(
        DECLINE,
        "Which single stock should I put my SIP money into?",
        "Give me one stock for my SIP money.",
        plan=STOCK_PICK,
    )
