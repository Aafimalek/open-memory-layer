"""Answers that need stored facts. Records are built by hand, so these tests do not depend on how facts are derived."""

from datetime import date
from typing import Any

import pytest

from memory_layer.models import Category, FactType, Family, MemoryRecord, PeriodSpec, QueryName, Status, Value
from tests.query_kit import Row, ask, forgot, ledger, month, said

ROWS: list[Row] = [
    ("2026-07-01", "NEFT CR-KITEWORKS PVT LTD-SALARY JUL", 50_000, Category.SALARY),
    ("2026-07-05", "ACH DR HARBOR FINANCE PL EMI 99", -9_000, Category.EMI),
    ("2026-07-09", "UPI/A LANDLORD/RENT/22", -15_000, Category.RENT),
    ("2026-07-12", "UPI/IRONPIT GYM/MEMBERSHIP", -1_000, Category.SUBSCRIPTION),
    ("2026-07-20", "TOPAZ CARD PAYMENT BBPS", -4_000, Category.CARD_PAYMENT),
    ("2026-08-01", "NEFT CR-KITEWORKS PVT LTD-SALARY AUG", 50_000, Category.SALARY),
    ("2026-08-03", "UPI/1/SWIGGY/x/Payment", -2_000, Category.FOOD),
    ("2026-08-05", "ACH DR HARBOR FINANCE PL EMI 99", -9_000, Category.EMI),
    ("2026-08-09", "UPI/A LANDLORD/RENT/23", -15_000, Category.RENT),
    ("2026-08-12", "UPI/IRONPIT GYM/MEMBERSHIP", -1_000, Category.SUBSCRIPTION),
    ("2026-09-01", "NEFT CR-KITEWORKS PVT LTD-SALARY SEP", 50_000, Category.SALARY),
    ("2026-09-05", "ACH DR HARBOR FINANCE PL EMI 99", -9_000, Category.EMI),
    ("2026-09-06", "UPI/1/SWIGGY/x/Payment", -700, Category.FOOD),
    ("2026-09-20", "TOPAZ CARD PAYMENT BBPS", -2_000, Category.CARD_PAYMENT),
]
"""July leaves 21,000 and August 23,000, so a typical month leaves 22,000. The latest balance is 1,82,300."""


def fact(key: str, value: Value, status: Status = Status.CURRENT, **given: Any) -> MemoryRecord:
    blank = {"type": FactType.OBSERVED, "valid_from": date(2026, 7, 1), "valid_to": None, "source": (), "confidence": 1}
    return MemoryRecord.model_validate({"key": key, "value": value, "status": status, **blank, **given})


def told(key: str, value: Value, status: Status = Status.CURRENT, **given: Any) -> MemoryRecord:
    return fact(key, value, status, type=FactType.STATED, source=("C01#1",), **given)


SALARY = fact("salary_amount", 50_000, source=("T1", "T6", "T11"))
EMI = fact("emi:harbor", 9_000, source=("T2", "T8", "T12"))
RENT = fact("rent_amount", 15_000, source=("T3", "T9"))
GYM = fact("subscription:ironpit", 1_000, source=("T4", "T10"))


def test_recall_current_fact_with_its_history() -> None:
    old = fact("rent_amount", 12_000, Status.SUPERSEDED, valid_to=date(2026, 7, 31))
    new = fact("rent_amount", 15_000, valid_from=date(2026, 8, 1))
    result = ask(ledger(ROWS, records=[old, new]), QueryName.RECALL, key="rent_amount")
    assert said(result).startswith("Your rent is ₹15,000 a month, seen in your bank data since 1 Aug 2026.")
    assert "It was ₹12,000 a month until 31 Jul 2026." in said(result)


def test_recall_conflict_shows_both_sides_with_dates() -> None:
    bank = fact("credit_card:topaz", "active", Status.CONFLICT, valid_from=date(2026, 7, 20), source=("T5", "T14"))
    user = told("credit_card:topaz", "closed", Status.CONFLICT, valid_from=date(2026, 8, 25))
    text = said(ask(ledger(ROWS, records=[bank, user]), QueryName.RECALL, key="credit_card:topaz"))
    assert "conflict" in text
    assert "your bank data still shows payments (20 Jul 2026 to 20 Sep 2026)" in text
    assert "you told me closed (from 25 Aug 2026)" in text


def test_recall_cancelled_and_scheduled_say_when() -> None:
    records = [
        fact("subscription:ironpit", 1_000, Status.SUPERSEDED, valid_to=date(2026, 8, 31)),
        told("subscription:ironpit", "cancelled", Status.CANCELLED, valid_from=date(2026, 8, 31)),
        RENT,
        told("rent_amount", 17_000, Status.SCHEDULED, valid_from=date(2026, 10, 1)),
        told("expected_income:bonus", 80_000, Status.SCHEDULED, due=date(2027, 3, 1)),
    ]
    book = ledger(ROWS, records=records)
    gym = said(ask(book, QueryName.RECALL, key="subscription:ironpit"))
    assert gym.startswith("Your Ironpit subscription is cancelled since 31 Aug 2026")
    assert "It was ₹1,000 a month until 31 Aug 2026" in gym
    rent = said(ask(book, QueryName.RECALL, key="rent"))
    assert "Your rent is scheduled to be ₹17,000 a month from 1 Oct 2026." in rent
    bonus = ask(book, QueryName.RECALL, key="expected_income")
    assert "₹80,000, due March 2027" in said(bonus)


@pytest.mark.parametrize("key", ["subscription:gym", "gym", "subscription", "Ironpit", "subscription:Ironpit Gym"])
def test_recall_understands_loose_keys(key: str) -> None:
    result = ask(ledger(ROWS, records=[SALARY, EMI, GYM]), QueryName.RECALL, key=key)
    assert result.values == (1_000.0,)
    assert len(result.lines) == 1


def test_recall_of_an_unknown_key_says_so_before_the_nearest_facts() -> None:
    book = ledger(ROWS, records=[SALARY, GYM])
    near = ask(book, QueryName.RECALL, key="subscription:moviebox")
    assert near.lines[0].startswith('I have nothing stored about "moviebox".')
    assert "Ironpit" in said(near)
    half = ask(ledger(ROWS, records=[EMI]), QueryName.RECALL, key="emi:car_loan")
    assert half.lines[0].startswith('I have nothing stored about "car loan".')
    none = ask(book, QueryName.RECALL, key="goal:boat")
    assert not none.ok
    assert said(none) == 'I have nothing stored about "boat".'


def test_recall_of_a_family_adds_the_total() -> None:
    result = ask(ledger(ROWS, records=[GYM, fact("subscription:moviebox", 499)]), QueryName.RECALL, key="subscription")
    assert "₹1,499 a month together" in said(result)


def test_forgotten_topic_gets_no_recall_and_no_neighbour() -> None:
    marker = forgot("personal loan", Family.EMI, Family.EMI_REMAINING, Family.LOAN, subject="harbor")
    alone = ledger(ROWS, records=[SALARY], markers=[marker])
    for key in ("emi:harbor", "emi", "loan", "personal loan", "emi:personal_loan", "Harbor"):
        result = ask(alone, QueryName.RECALL, key=key)
        assert not result.ok
        assert said(result) == "You asked me to forget your personal loan, so I don't have any details about it."
    rows: list[Row] = [*ROWS, ("2026-09-08", "ACH DR MERIDIAN HOME LOAN EMI", -20_000, Category.EMI)]
    other = ledger(rows, records=[SALARY, fact("emi:meridian", 20_000, source=("T15",))], markers=[marker])
    assert "Meridian" not in said(ask(other, QueryName.RECALL, key="personal loan"))
    assert said(ask(other, QueryName.RECALL, key="emi:meridian")).startswith("Your Meridian EMI is ₹20,000")
    both = said(ask(other, QueryName.RECALL, key="emi"))
    assert "Meridian" in both
    assert "leaves out your personal loan, which you asked me to forget" in both


def test_share_of_income_for_a_fact_and_for_plain_spending() -> None:
    book = ledger(ROWS, records=[SALARY, EMI])
    loan = ask(book, QueryName.SHARE_OF_INCOME, category=Category.EMI)
    assert loan.values == (18.0, 9_000.0, 50_000.0)
    assert said(loan) == "Your Harbor EMI takes 18.0% of your salary: ₹9,000 of ₹50,000 a month."
    food = ask(book, QueryName.SHARE_OF_INCOME, category=Category.FOOD)
    assert food.values == (2.0, 1_000.0, 50_000.0)


def test_share_of_income_needs_a_salary_it_may_use() -> None:
    unknown = ask(ledger(ROWS, records=[EMI]), QueryName.SHARE_OF_INCOME, key="emi")
    assert not unknown.ok
    assert "don't know your current salary" in said(unknown)
    marker = forgot("salary", Family.SALARY_AMOUNT, Family.SALARY_DAY)
    hidden = ask(ledger(ROWS, records=[EMI], markers=[marker]), QueryName.SHARE_OF_INCOME, key="emi")
    assert "forget your salary" in said(hidden)
    assert hidden.values == ()


def test_income_change_past_and_scheduled() -> None:
    old = fact("salary_amount", 40_000, Status.SUPERSEDED, valid_to=date(2026, 7, 31))
    new = fact("salary_amount", 50_000, valid_from=date(2026, 8, 1))
    past = ask(ledger(ROWS, records=[old, new]), QueryName.INCOME_CHANGE)
    assert past.values == (10_000.0, 50_000.0, 40_000.0, 25.0)
    assert "₹10,000 a month more" in said(past)
    later = told("salary_amount", 45_000, Status.SCHEDULED, valid_from=date(2026, 11, 1))
    ahead = ask(ledger(ROWS, records=[new, later]), QueryName.INCOME_CHANGE)
    assert ahead.values == (5_000.0, 45_000.0, 50_000.0, 10.0)
    assert "₹5,000 less (10.0%)" in said(ahead)


def test_what_if_adds_a_monthly_cost_and_a_one_off() -> None:
    result = ask(ledger(ROWS, records=[SALARY, EMI, RENT]), QueryName.WHAT_IF, amount=6_000, one_off=32_000)
    assert result.values == (16_000.0, 22_000.0, 6_000.0, 30.0, 18.0, 32_000.0, 182_300.0, 150_300.0)
    assert "EMIs would take 30.0% of your salary, up from 18.0%" in said(result)
    assert "2.0 months of what is left" in said(result)


@pytest.mark.parametrize("given", [{"amount": 17_000}, {"amount": 2_000}, {"amount": 17_000, "key": "rent_amount"}])
def test_what_if_knows_a_scheduled_rent_from_an_extra_cost(given: dict[str, object]) -> None:
    rise = told("rent_amount", 17_000, Status.SCHEDULED, valid_from=date(2026, 10, 1))
    result = ask(ledger(ROWS, records=[RENT, rise]), QueryName.WHAT_IF, **given)
    assert result.values[:2] == (20_000.0, 22_000.0)


@pytest.mark.parametrize("given", [{}, {"amount": 8_000}, {"key": "rent_amount", "amount": 8_000}])
def test_what_if_takes_off_cash_rent_once(given: dict[str, object]) -> None:
    rows = [row for row in ROWS if row[3] is not Category.RENT]
    result = ask(ledger(rows, records=[told("rent_amount", 8_000)]), QueryName.WHAT_IF, **given)
    assert result.values == (29_000.0,)
    assert "not in your bank data" in said(result)


def test_saving_needed_spreads_a_goal_over_the_months_left() -> None:
    goal = told("goal:school_fees", 90_000, due=date(2026, 12, 1))
    result = ask(ledger(ROWS, records=[goal]), QueryName.SAVING_NEEDED, key="goal:fees")
    assert result.values == (30_000.0, 90_000.0, 22_000.0)
    assert "₹30,000 a month for 3 months to reach ₹90,000 by December 2026" in said(result)


@pytest.mark.parametrize(
    ("due", "ok", "words"),
    [
        (None, False, "not by when"),
        (date(2026, 8, 15), False, "has passed"),
        (date(2026, 9, 1), True, "at once"),
    ],
)
def test_saving_needed_without_time_left(due: date | None, ok: bool, words: str) -> None:
    result = ask(ledger(ROWS, records=[told("goal:trip", 10_000, due=due)]), QueryName.SAVING_NEEDED)
    assert result.ok is ok
    assert words in said(result)


def test_saving_needed_without_a_goal() -> None:
    assert not ask(ledger(ROWS), QueryName.SAVING_NEEDED).ok


def test_annual_cost_of_a_fact_a_cancelled_one_and_a_category() -> None:
    ended = [
        fact("subscription:moviebox", 200, Status.SUPERSEDED, valid_to=date(2026, 8, 1)),
        told("subscription:moviebox", "cancelled", Status.CANCELLED, valid_from=date(2026, 8, 1)),
    ]
    book = ledger(ROWS, records=[GYM, *ended])
    gym = ask(book, QueryName.ANNUAL_COST, key="subscription:ironpit")
    assert gym.values == (12_000.0, 1_000.0)
    assert said(gym) == "Your Ironpit subscription comes to ₹12,000 a year, at ₹1,000 a month."
    gone = ask(book, QueryName.ANNUAL_COST, key="subscription:moviebox")
    assert "is cancelled since 1 Aug 2026" in said(gone)
    assert gone.values == (2_400.0, 200.0)
    food = ask(book, QueryName.ANNUAL_COST, category=Category.FOOD)
    assert food.values == (12_000.0, 1_000.0)


def test_avg_payment_defaults_to_the_life_of_the_payment() -> None:
    card = ask(ledger(ROWS), QueryName.AVG_PAYMENT, key="credit_card:topaz")
    assert card.values == (2_000.0, 6_000.0, 3_000.0)
    assert "2 payments in 3 months" in said(card)
    july = ask(ledger(ROWS), QueryName.AVG_PAYMENT, key="credit_card:topaz", period=month(7))
    assert july.values[0] == 4_000.0


def test_avg_payment_leaves_out_the_running_month_for_everyday_spending() -> None:
    period = PeriodSpec(kind="month_range", year=2026, month=8, day=None, end_year=2026, end_month=9, n=None)
    food = ask(ledger(ROWS), QueryName.AVG_PAYMENT, category=Category.FOOD, period=period)
    assert food.values[0] == 2_000.0
    assert "September 2026 is not counted, because it is not over" in said(food)


def test_avg_payment_for_cash_rent_uses_what_the_user_said() -> None:
    rows = [row for row in ROWS if row[3] is not Category.RENT]
    result = ask(ledger(rows, records=[told("rent_amount", 8_000)]), QueryName.AVG_PAYMENT, key="rent_amount")
    assert result.values == (8_000.0,)
    assert "I see no bank payments for rent" in said(result)


def test_what_is_left_ignores_months_before_a_raise() -> None:
    """Pay went from 50,000 to 80,000 in September. July and August say nothing about a month now."""
    rows: list[Row] = []
    for m, pay in ((7, 50_000), (8, 50_000), (9, 80_000), (10, 80_000)):
        rows += [
            (f"2026-{m:02d}-01", "NEFT CR-VELTRIX LTD-SALARY", pay, Category.SALARY),
            (f"2026-{m:02d}-09", "UPI/1/ZOMATO/z@x/Payment", -10_000, Category.FOOD),
        ]
    facts = [
        fact("salary_amount", 50_000, Status.SUPERSEDED, valid_to=date(2026, 8, 31)),
        fact("salary_amount", 80_000, valid_from=date(2026, 9, 1)),
    ]
    result = ask(ledger(rows, as_of=date(2026, 10, 31), records=facts), QueryName.WHAT_IF)
    assert result.values == (70_000.0,)
    assert "since your salary or rent last changed" in said(result)
