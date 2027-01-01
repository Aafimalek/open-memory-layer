from datetime import date, datetime

import pytest

from memory_layer.models import Category, Evidence, FactType, Op, Transaction, Value
from memory_layer.naming import brand
from memory_layer.recurring import observe

END_OF_YEAR = date(2026, 12, 31)


def paid(narration: str, category: Category, rupees: float, *days: str) -> list[Transaction]:
    """One row per day, given as "MM-DD" in 2026 or "YYYY-MM-DD"."""
    dates = [date.fromisoformat(d if len(d) > 5 else f"2026-{d}") for d in days]
    return [
        Transaction(
            txn_id=f"{narration}@{day}",
            user_id="A",
            date=day,
            description=narration,
            amount_paise=round(rupees * 100),
            direction="credit" if category is Category.SALARY else "debit",
            balance_paise=0,
            category=category,
            payee=brand(narration),
        )
        for day in dates
    ]


def salary(employer: str, rupees: float, *days: str) -> list[Transaction]:
    return paid(f"NEFT CR {employer} SALARY", Category.SALARY, rupees, *days)


def rent(landlord: str, rupees: float, *days: str) -> list[Transaction]:
    return paid(f"UPI/{landlord}/RENT", Category.RENT, rupees, *days)


def values(found: list[Evidence], key: str) -> list[tuple[Value | None, str]]:
    return [(e.value, e.effective_from.isoformat()[5:]) for e in found if e.key == key and e.op is Op.ASSERT]


def asserted(found: list[Evidence]) -> set[str]:
    return {e.key for e in found if e.op is Op.ASSERT}


def ended(found: list[Evidence]) -> dict[str, date]:
    return {e.key: e.effective_from for e in found if e.op is Op.END}


def test_a_steady_loan_is_one_fact_with_every_payment_as_source() -> None:
    rows = paid("ACH DR KAVERI CAPITAL PL EMI 88", Category.EMI, 9100.5, "07-05", "08-05", "09-05")
    assert observe(rows, date(2026, 9, 10)) == [
        Evidence(
            key="emi:kaveri",
            value=9100.5,
            origin=FactType.OBSERVED,
            effective_from=date(2026, 7, 5),
            last_seen=date(2026, 9, 5),
            recorded_at=datetime(2026, 9, 5),
            source=tuple(r.txn_id for r in rows),
            confidence=0.95,
            label="personal loan",
        )
    ]


def test_rows_after_the_cut_are_ignored_and_confidence_grows() -> None:
    rows = rent("MEENA IYER", 20000, "07-03", "08-03", "09-03")
    seen = [observe(rows, date(2026, month, 20)) for month in (6, 7, 8, 9)]
    assert [[(e.last_seen, e.confidence) for e in found] for found in seen] == [
        [],
        [(date(2026, 7, 3), 0.70)],
        [(date(2026, 8, 3), 0.90)],
        [(date(2026, 9, 3), 0.95)],
    ]


# --- Salary


def test_new_employer_and_payday_in_the_same_month() -> None:
    rows = salary("KAVERI LABS", 90000, "08-01", "09-01", "10-01") + salary("TULIP FOODS", 120000, "10-28", "11-28")
    found = observe(rows, END_OF_YEAR)
    assert values(found, "employer") == [("Kaveri Labs", "08-01"), ("Tulip Foods", "10-28")]
    assert values(found, "salary_amount") == [(90000, "08-01"), (120000, "10-28")]
    assert values(found, "salary_day") == [(1, "08-01"), (28, "10-28")]
    assert ended(found) == {}


def test_employers_that_share_a_first_word_are_different() -> None:
    rows = salary("KAVERI LABS", 90000, "08-01", "09-01") + salary("KAVERI FOODS", 90000, "10-01")
    found = observe(rows, END_OF_YEAR)
    assert values(found, "employer") == [("Kaveri Labs", "08-01"), ("Kaveri Foods", "10-01")]
    assert values(found, "salary_amount") == [(90000, "08-01")]
    assert values(found, "salary_day") == [(1, "08-01")]


def test_a_shortened_employer_name_is_not_a_new_job() -> None:
    rows = salary("KAVERI TECHNOLOGIES", 90000, "08-01") + salary("KAVERI TECH", 90000, "09-01", "10-01")
    assert values(observe(rows, END_OF_YEAR), "employer") == [("Kaveri Technologies", "08-01")]


@pytest.mark.parametrize("extra", ["KAVERI LABS", "SIDE GIG"])
def test_a_bonus_or_side_income_does_not_replace_the_salary(extra: str) -> None:
    rows = salary("KAVERI LABS", 90000, "08-01", "09-01", "10-01", "11-01") + salary(extra, 200000, "09-15")
    found = observe(rows, END_OF_YEAR)
    assert values(found, "employer") == [("Kaveri Labs", "08-01")]
    assert values(found, "salary_amount") == [(90000, "08-01")]


def test_a_raise_above_two_percent_is_a_new_value() -> None:
    rows = salary("KAVERI LABS", 90000, "08-01", "09-01") + salary("KAVERI LABS", 91000, "10-01")
    assert len(values(observe(rows, END_OF_YEAR), "salary_amount")) == 1
    rows += salary("KAVERI LABS", 99000, "11-01")
    assert values(observe(rows, END_OF_YEAR), "salary_amount")[1:] == [(99000, "11-01")]


@pytest.mark.parametrize(
    ("days", "payday"),
    [
        (["2026-12-30", "2027-01-30", "2027-02-28", "2027-03-30"], 30),
        (["2027-01-30", "2027-02-28"], 30),
        (["2027-02-28", "2027-03-30"], 30),
        (["2026-07-30", "2026-08-31", "2026-09-30", "2026-10-31"], 30),
        (["2026-07-31", "2026-08-31"], 31),
        # 1 August 2026 is a Saturday and 1 November a Sunday.
        (["2026-07-01", "2026-08-03"], 1),
        (["2026-07-01", "2026-07-31", "2026-09-01", "2026-10-01", "2026-10-30"], 1),
    ],
)
def test_payday_survives_short_months_and_weekends(days: list[str], payday: int) -> None:
    found = observe(salary("KAVERI LABS", 90000, *days), date(2027, 3, 31))
    assert [e.value for e in found if e.key == "salary_day"] == [payday]


def test_the_same_employer_can_move_payday() -> None:
    rows = salary("KAVERI LABS", 90000, "07-01", "08-01", "09-01", "10-07")
    assert values(observe(rows, END_OF_YEAR), "salary_day") == [(1, "07-01")]
    rows += salary("KAVERI LABS", 90000, "11-07")
    assert values(observe(rows, END_OF_YEAR), "salary_day") == [(1, "07-01"), (7, "10-07")]


def test_no_employer_is_invented_when_the_bank_names_none() -> None:
    found = observe(paid("NEFT CR SALARY JUL", Category.SALARY, 90000, "07-01"), END_OF_YEAR)
    assert asserted(found) == {"salary_amount", "salary_day"}


def test_weekly_wages_are_not_a_monthly_salary() -> None:
    rows = salary("KAVERI LABS", 8000, *[f"08-{d:02d}" for d in (1, 8, 15, 22, 29)])
    assert observe(rows, END_OF_YEAR) == []


# --- Rent


@pytest.mark.parametrize("landlord", ["MEENA IYER", "K RAO"])
def test_rent_change_with_the_same_or_a_new_landlord(landlord: str) -> None:
    rows = rent("MEENA IYER", 20000, "08-03", "09-03", "10-03") + rent(landlord, 24000, "11-03", "12-03")
    found = observe(rows, END_OF_YEAR)
    assert values(found, "rent_amount") == [(20000, "08-03"), (24000, "11-03")]


def test_new_landlord_paid_just_before_the_old_one_is_done() -> None:
    rows = rent("MEENA IYER", 20000, "08-03", "09-03", "10-03") + rent("K RAO", 24000, "10-01", "11-01")
    found = observe(rows, END_OF_YEAR)
    assert values(found, "rent_amount") == [(20000, "08-03"), (24000, "10-01")]


# --- Loans, SIPs, and subscriptions


def test_two_subscriptions_of_equal_price_stay_apart() -> None:
    rows = paid("NETFLIX.COM SI", Category.SUBSCRIPTION, 199, "08-12", "09-12", "10-12")
    rows += paid("HOTSTAR SI", Category.SUBSCRIPTION, 199, "08-14", "09-14", "10-14")
    assert asserted(observe(rows, date(2026, 10, 20))) == {"subscription:netflix", "subscription:hotstar"}


def test_switching_service_at_the_same_price_ends_one_and_starts_the_other() -> None:
    rows = paid("NETFLIX.COM SI", Category.SUBSCRIPTION, 199, "07-12", "08-12")
    rows += paid("HOTSTAR SI", Category.SUBSCRIPTION, 199, "09-12", "10-12")
    found = observe(rows, date(2026, 10, 20))
    assert values(found, "subscription:netflix") == [(199, "07-12")]
    assert values(found, "subscription:hotstar") == [(199, "09-12")]
    assert ended(found) == {"subscription:netflix": date(2026, 9, 12)}


def test_one_loan_under_two_names_is_one_stream() -> None:
    rows = paid("ACH DR KAVERI CAPITAL EMI", Category.EMI, 9137, "07-05", "08-05")
    rows += paid("NACH KCPL EMI", Category.EMI, 9137, "09-05", "10-05")
    found = observe(rows, date(2026, 10, 20))
    assert [(e.key, len(e.source)) for e in found] == [("emi:kaveri", 4)]


def test_two_loans_from_one_bank_keep_separate_keys() -> None:
    rows = paid("KAVERI BANK HOME LOAN EMI", Category.EMI, 42000, "07-05", "08-05", "09-05")
    rows += paid("KAVERI BANK CAR LOAN EMI", Category.EMI, 11000, "08-03", "09-03")
    rows += paid("KAVERI BANK EMI BOUNCE CHARGE", Category.EMI, 590, "08-07")
    found = observe(rows, date(2026, 9, 20))
    assert [(e.key, e.value, e.label) for e in found] == [
        ("emi:kaveri", 42000, "home loan"),
        ("emi:kaveri_2", 11000, "car loan"),
    ]


def test_price_change_starts_a_new_version() -> None:
    rows = paid("SPOTIFY SI", Category.SUBSCRIPTION, 119, "07-18", "08-18")
    rows += paid("SPOTIFY SI", Category.SUBSCRIPTION, 139, "09-18")
    found = observe(rows, date(2026, 9, 20))
    assert [(e.value, e.confidence) for e in found] == [(119, 0.90), (139, 0.70)]


@pytest.mark.parametrize(
    ("narration", "category", "key"),
    [
        ("ACH DR TULIP MF SIP 12", Category.INVESTMENT, "sip:tulip"),
        ("UPI/IRONHOUSE GYM/MEMBERSHIP", Category.SUBSCRIPTION, "subscription:ironhouse"),
        ("NACH KAVERI EMI", Category.EMI, "emi:kaveri"),
    ],
)
def test_one_payment_counts_only_when_its_wording_says_it_repeats(narration: str, category: Category, key: str) -> None:
    found = observe(paid(narration, category, 1500, "07-05"), date(2026, 7, 20))
    assert [(e.key, e.confidence) for e in found] == [(key, 0.70)]
    assert observe(paid("TULIP ONLINE", category, 1500, "07-05"), date(2026, 7, 20)) == []


def test_unnamed_payments_need_a_monthly_rhythm_and_a_repeated_amount() -> None:
    def seen(rows: list[Transaction]) -> set[str]:
        return asserted(observe(rows, date(2026, 9, 25)))

    def groww(rupees: float, *days: str) -> list[Transaction]:
        return paid("GROWW", Category.INVESTMENT, rupees, *days)

    assert seen(groww(5000, "07-05", "08-05", "09-06")) == {"sip:groww"}
    assert seen(groww(5000, "07-05", "09-05")) == {"sip:groww"}
    assert seen(groww(5000, "07-01", "08-15")) == set()
    assert seen(groww(5000, "07-05") + groww(9000, "08-05") + groww(2000, "09-05")) == set()


@pytest.mark.parametrize(
    ("narration", "label"),
    [
        ("KAVERI PERSONAL LOAN EMI", "personal loan"),
        ("KAVERI HL EMI", "home loan"),
        ("KAVERI VEHICLE LOAN EMI", "car loan"),
        ("KAVERI AUTO DEBIT EMI", "loan"),
        ("HOME CREDIT EMI", "loan"),
    ],
)
def test_loan_labels(narration: str, label: str) -> None:
    assert observe(paid(narration, Category.EMI, 5000, "07-05"), date(2026, 7, 20))[0].label == label


# --- Cards


def test_a_card_is_active_whatever_the_amounts() -> None:
    rows = paid("COBALT CARD PAYMENT BBPS", Category.CARD_PAYMENT, 8000, "07-18")
    assert observe(rows, END_OF_YEAR) == []
    rows += paid("COBALT CARD PAYMENT BBPS", Category.CARD_PAYMENT, 300, "08-18", "10-18")
    found = observe(rows, END_OF_YEAR)
    assert [(e.key, e.value, len(e.source)) for e in found] == [("credit_card:cobalt", "active", 3)]


def test_a_bill_app_is_not_a_card() -> None:
    rows = paid("UPI/612345678901/CRED/cred@axisb/Payment", Category.CARD_PAYMENT, 8000, "07-18", "08-18", "09-18")
    assert observe(rows, END_OF_YEAR) == []


# --- Lapses


def test_a_lapse_shows_after_ten_days_of_grace() -> None:
    rows = paid("NETFLIX.COM SI", Category.SUBSCRIPTION, 649, "07-12", "08-12")
    assert ended(observe(rows, date(2026, 9, 22))) == {}
    lapse = observe(rows, date(2026, 9, 23))[-1]
    assert lapse == Evidence(
        key="subscription:netflix",
        op=Op.END,
        value=None,
        origin=FactType.INFERRED,
        effective_from=date(2026, 9, 12),
        recorded_at=datetime(2026, 9, 23),
        source=(rows[-1].txn_id,),
        confidence=0.6,
        label="subscription",
    )


def test_salary_rent_and_cards_never_lapse() -> None:
    rows = salary("KAVERI LABS", 90000, "07-01", "08-01") + rent("MEENA IYER", 20000, "07-03", "08-03")
    rows += paid("COBALT CARD PAYMENT", Category.CARD_PAYMENT, 8000, "07-18", "08-18")
    assert ended(observe(rows, END_OF_YEAR)) == {}


def test_everyday_spending_is_not_a_fact() -> None:
    rows = paid("SWIGGY", Category.FOOD, 500, "07-05", "08-05", "09-05")
    rows += paid("BILLPAY/BESCOM", Category.UTILITIES, 999, "07-15", "08-15", "09-15")
    assert observe(rows, END_OF_YEAR) == []


def test_a_yearly_plan_is_not_a_monthly_fact() -> None:
    rows = paid("HOTSTAR SUBSCRIPTION ANNUAL", Category.SUBSCRIPTION, 1_499, "2026-08-10")
    assert observe(rows, date(2026, 12, 20)) == []


def test_a_one_rupee_salary_is_not_an_employer() -> None:
    assert observe(salary("VELTRIX", 1, "2026-08-10"), date(2026, 12, 20)) == []
