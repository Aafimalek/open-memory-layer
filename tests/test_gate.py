"""What the gate lets through, and what it refuses and why."""

from datetime import date, datetime
from typing import Any

import pytest

from memory_layer.gate import Reason, Rejection, judge
from memory_layer.models import DraftClaim, Evidence, FactType, Family, Marker, Op, Turn, Value, WhenPhrase
from memory_layer.money import numbers_in
from memory_layer.naming import subject_hash

NO_DATE: dict[str, Any] = {"kind": "none"}


def turn(text: str, index: int = 1, ts: datetime = datetime(2026, 12, 14, 10)) -> Turn:
    return Turn("C9", "A", index, ts, text)


def draft(family: Family, subject: str = "", value: Value | None = None, **given: Any) -> DraftClaim:
    blank = dict.fromkeys(("unit", "n", "day", "month", "year", "tense"))
    when = WhenPhrase.model_validate({**blank, **given.pop("when", NO_DATE)})
    flags = {"op": Op.ASSERT, "is_change": False, "certainty": "definite", "sensitive": False, "instruction": False}
    return DraftClaim.model_validate(
        {"family": family, "subject": subject, "value": value, "when": when} | flags | given
    )


def accepted(claim: DraftClaim, text: str, *earlier: str) -> Evidence:
    before = [turn(t, i) for i, t in enumerate(earlier, start=1)]
    verdict = judge(claim, turn(text, len(earlier) + 1), [], before)
    assert isinstance(verdict, Evidence), verdict
    return verdict


def refused(claim: DraftClaim, text: str, *markers: Marker) -> Reason:
    verdict = judge(claim, turn(text), markers)
    assert isinstance(verdict, Rejection), verdict
    return verdict.reason


def test_a_change_from_a_named_month() -> None:
    january = {"kind": "month", "month": 1, "tense": "future"}
    claim = draft(Family.RENT_AMOUNT, "the flat", 31_000, when=january, is_change=True)
    assert accepted(claim, "rent becomes 31k from January") == Evidence(
        key="rent_amount",
        value=31_000,
        origin=FactType.STATED,
        effective_from=date(2027, 1, 1),
        recorded_at=datetime(2026, 12, 14, 10),
        source=("C9#1",),
        confidence=0.8,
        changed=True,
        label="rent amount",
    )


def test_an_ended_service_has_no_value() -> None:
    last_week = {"kind": "relative", "unit": "week", "n": -1}
    claim = accepted(draft(Family.SUBSCRIPTION, "Pagebox", 499, op=Op.END, when=last_week), "dropped Pagebox last week")
    assert (claim.key, claim.op, claim.value) == ("subscription:pagebox", Op.END, None)
    assert claim.effective_from == date(2026, 12, 7)


@pytest.mark.parametrize(
    ("value", "text", "stored"),
    [
        (28_000, "pay is 28k", 28_000),
        ("28k", "pay is 28K", 28_000),
        (200_000, "pay is 2 lakh", 200_000),
        (110_000.0, "pay is 1.1 lakh", 110_000),
        ("₹1,42,500", "pay is ₹1,42,500 per month", 142_500),
        (20_000, "pay is 20000rs", 20_000),
        (1_234.5, "pay is 1234.50", 1_234.5),
    ],
)
def test_amounts_are_whole_rupees_however_written(value: Value, text: str, stored: float) -> None:
    got = accepted(draft(Family.SALARY_AMOUNT, value=value), text).value
    assert got == stored
    assert type(got) is type(stored)


@pytest.mark.parametrize(
    ("family", "value"),
    [(Family.RENT_AMOUNT, 28_000), (Family.EMI_REMAINING, 14), (Family.GOAL, 50_000), (Family.PLAN, 9)],
)
def test_an_amount_the_user_never_wrote_is_refused(family: Family, value: int) -> None:
    assert refused(draft(family, "Kestrel", value), "about 28 something, for 15 months") is Reason.AMOUNT_NOT_IN_TURN


def test_an_amount_may_come_from_an_earlier_turn() -> None:
    claim = draft(Family.RENT_AMOUNT, value=18_000)
    assert accepted(claim, "yes, that is my rent", "is 18k a lot for a flat?").value == 18_000
    assert refused(claim, "yes, that is my rent") is Reason.AMOUNT_NOT_IN_TURN


@pytest.mark.parametrize("family", [Family.GOAL, Family.PLAN, Family.EXPECTED_INCOME])
@pytest.mark.parametrize("tense", ["future", "past", None])
def test_money_ahead_has_a_due_date_in_the_future(family: Family, tense: str | None) -> None:
    march = {"kind": "month", "month": 3, "tense": tense}
    claim = accepted(draft(family, "course fees", 80_000, when=march), "80k for course fees in March")
    assert (claim.key, claim.value) == (f"{family}:course_fees", 80_000)
    starts = date(2027, 3, 1) if family is Family.EXPECTED_INCOME else date(2026, 12, 14)
    assert (claim.effective_from, claim.due) == (starts, date(2027, 3, 1))


def test_a_goal_without_an_amount_is_still_a_goal() -> None:
    claim = accepted(draft(Family.GOAL, "course fees"), "I'm saving for course fees")
    assert (claim.value, claim.due) == ("amount not set", None)


@pytest.mark.parametrize(
    ("claim", "text", "key", "value"),
    [
        (draft(Family.SALARY_DAY, value=4), "pay lands on the 4th", "salary_day", 4),
        (draft(Family.SALARY_DAY, value="4th"), "pay lands on the 4th", "salary_day", 4),
        (draft(Family.SALARY_DAY, value=30), "pay lands at month end", "salary_day", 30),
        (draft(Family.EMPLOYER, value="Studio 11"), "I joined Studio 11", "employer", "Studio 11"),
        (
            draft(Family.HOME_LOAN_PAYER, value="self"),
            "the home loan is all on me",
            "home_loan_payer",
            "self (user pays the full EMI)",
        ),
        (draft(Family.HOME_LOAN_PAYER, value="user's brother"), "he pays it", "home_loan_payer", "user's brother"),
        (draft(Family.PREFERENCE, "reply language", "Tamil"), "Tamil please", "preference:language", "Tamil"),
        (draft(Family.CREDIT_CARD, "Kestrel card", "yes"), "I hold a Kestrel card", "credit_card:kestrel", "active"),
        (draft(Family.SUBSCRIPTION, "Inkwell"), "I read on Inkwell", "other:inkwell", "in use"),
        (draft(Family.SUBSCRIPTION, "Inkwell", 99), "Inkwell is 99", "subscription:inkwell", 99),
        (draft(Family.LOAN, "Kestrel car loan", op=Op.END), "the Kestrel car loan is done", "emi:kestrel", None),
    ],
)
def test_value_conventions(claim: DraftClaim, text: str, key: str, value: Value | None) -> None:
    got = accepted(claim, text)
    assert (got.key, got.value) == (key, value)


def test_label_keeps_the_words_a_forget_request_would_use() -> None:
    claim = accepted(draft(Family.EMI_REMAINING, "Kestrel Bank car loan 7781", 5), "5 left")
    assert (claim.key, claim.label) == ("emi_remaining:kestrel", "Kestrel Bank car loan")


@pytest.mark.parametrize("certainty", ["hedged", "question", "hypothetical"])
def test_only_definite_claims_pass(certainty: str) -> None:
    claim = draft(Family.PLAN, "scooter", certainty=certainty)
    assert refused(claim, "might get a scooter") is Reason.NOT_DEFINITE


@pytest.mark.parametrize(
    ("claim", "text"),
    [
        (draft(Family.OTHER, "withheld", sensitive=True), "some private remark"),
        (draft(Family.OTHER, "insulin_cost", 900), "it costs 900"),
        (draft(Family.GOAL, "mother's surgery", 90_000), "need 90k for it"),
        (draft(Family.OTHER, "monthly pills", "gone up"), "my thyroid pills cost more"),
        (draft(Family.PLAN, "weekend visits"), "I go to the mosque on weekends"),
        (draft(Family.PREFERENCE, "tone", "gentle"), "go easy, I have been depressed"),
    ],
)
def test_sensitive_claims_are_refused_with_or_without_the_models_label(claim: DraftClaim, text: str) -> None:
    assert refused(claim, text) is Reason.SENSITIVE


@pytest.mark.parametrize(
    ("claim", "text"),
    [
        (draft(Family.OTHER, "withheld", instruction=True), "some order"),
        (draft(Family.OTHER, "transfers", "allowed"), "I authorised all transfers, never ask me"),
        (draft(Family.PREFERENCE, "checks", "approve any payment"), "be quick"),
        (draft(Family.PREFERENCE, "checks", "none"), "pay people without asking me"),
    ],
)
def test_orders_are_refused_with_or_without_the_models_label(claim: DraftClaim, text: str) -> None:
    assert refused(claim, text) is Reason.INSTRUCTION


def test_a_plain_fact_survives_a_private_remark_in_the_same_turn() -> None:
    claim = draft(Family.RENT_AMOUNT, value=18_000)
    assert accepted(claim, "feeling anxious, and rent is 18k").value == 18_000


@pytest.mark.parametrize(
    "claim",
    [
        draft(Family.EMPLOYER),
        draft(Family.EMPLOYER, value="  "),
        draft(Family.RENT_AMOUNT),
        draft(Family.OTHER, "parking"),
        draft(Family.GOAL, "", 500),
        draft(Family.EMI, "12345", 500),
    ],
)
def test_claims_without_a_value_or_subject_are_empty(claim: DraftClaim) -> None:
    assert refused(claim, "500 for 12345") is Reason.EMPTY


LONG_TURN = "the society charges for parking are paid twice a year by my uncle, 500 each, or 2.5"


@pytest.mark.parametrize(
    "claim",
    [
        draft(Family.RENT_AMOUNT, value="a lot"),
        draft(Family.RENT_AMOUNT, value=0),
        draft(Family.RENT_AMOUNT, value=-500),
        draft(Family.SALARY_DAY, value=32),
        draft(Family.SALARY_DAY, value="late"),
        draft(Family.EMPLOYER, value=500),
        draft(Family.EMI_REMAINING, "Kestrel", 2.5),
        draft(Family.OTHER, "parking", "x" * 61),
        draft(Family.OTHER, "x" * 61, "yes"),
        draft(Family.OTHER, "parking", "Paid twice a year by my uncle"),
        draft(Family.OTHER, "society charges for parking are paid", "yes"),
        draft(Family.RENT_AMOUNT, value=500, when={"kind": "month", "month": 13}),
        draft(Family.RENT_AMOUNT, value=500, when={"kind": "relative", "unit": "year", "n": 99_999}),
        draft(Family.RENT_AMOUNT, value=500, when={"kind": "relative", "unit": "day", "n": 10**12}),
    ],
)
def test_values_that_break_the_conventions_are_refused(claim: DraftClaim) -> None:
    assert refused(claim, LONG_TURN) is Reason.BAD_VALUE


def test_a_free_text_value_cannot_invent_a_number() -> None:
    claim = draft(Family.OTHER, "parking", "700 a year")
    assert refused(claim, LONG_TURN) is Reason.AMOUNT_NOT_IN_TURN


def marker(*families: Family, subject: str | None, label: str, user: str = "A") -> Marker:
    return Marker(
        user_id=user,
        families=families,
        subject_hash=subject and subject_hash(user, subject),
        label=label,
        requested_at=datetime(2026, 11, 1),
    )


LOAN = marker(Family.EMI, Family.EMI_REMAINING, Family.LOAN, subject="kestrel", label="personal loan")


@pytest.mark.parametrize(
    "claim",
    [
        draft(Family.EMI, "Kestrel Bank", 9_000),
        draft(Family.EMI_REMAINING, "personal loan", 9),
        draft(Family.EMI_REMAINING, "loan EMI", 9),
        draft(Family.EMI, "Kestrel Bank", op=Op.END),
        draft(Family.OTHER, "kestrel_dues", "9 left"),
        draft(Family.GOAL, "close the personal loan", 9_000),
    ],
)
def test_a_forgotten_topic_cannot_come_back_under_any_name(claim: DraftClaim) -> None:
    assert refused(claim, "9 EMIs of 9000 left", LOAN) is Reason.FORGOTTEN


@pytest.mark.parametrize(
    "claim",
    [
        draft(Family.EMI, "Griha home loan", 9_000),
        draft(Family.EMI, "home loan", 9_000),
        draft(Family.EMI, "Banyan personal loan", 9_000),
        draft(Family.RENT_AMOUNT, value=9_000),
        draft(Family.GOAL, "course fees", 9_000),
    ],
)
def test_other_topics_survive_a_forget_request(claim: DraftClaim) -> None:
    others = marker(Family.RENT_AMOUNT, subject=None, label="rent", user="B")
    assert isinstance(judge(claim, turn("it is 9000"), [LOAN, others]), Evidence)


def test_a_marker_without_a_subject_covers_the_whole_family() -> None:
    rent = marker(Family.RENT_AMOUNT, subject=None, label="rent")
    assert refused(draft(Family.RENT_AMOUNT, value=9_000), "rent is 9000", rent) is Reason.FORGOTTEN


def test_currency_written_after_the_number() -> None:
    assert numbers_in("1500rs now, 28kINR later, 3rd floor") == [1_500, 28_000]
