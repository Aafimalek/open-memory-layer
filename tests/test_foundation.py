from datetime import date, datetime
from pathlib import Path

import pytest

from memory_layer.ledger import Store
from memory_layer.models import Evidence, FactType, Family, Marker, PeriodSpec, WhenPhrase
from memory_layer.money import numbers_in, rupees
from memory_layer.naming import brand, make_key, payee_name
from memory_layer.when import Period, resolve_period, resolve_when


@pytest.mark.parametrize(
    ("text", "slug"),
    [
        ("UPI/FITZONE GYM/MEMBERSHIP", "fitzone"),
        ("NETFLIX.COM SI 774079", "netflix"),
        ("ACH DR ZENITH MF SIP 7637601", "zenith"),
        ("GRIHA HOME LOAN EMI A/C 3304419 INSTALMENT FOR JUL 2026", "griha"),
        ("ACH DR SURYA FINANCE LTD PL EMI 77812", "surya"),
        ("the Surya Finance personal loan", "surya"),
        ("ORION CARD PAYMENT BBPS", "orion"),
        ("IMPS/P2P/RENT TO S DESAI", "desai"),
        ("UPI/431116573584/CHAAYOS/chaayos@icici/Payment", "chaayos"),
    ],
)
def test_bank_and_chat_wording_share_one_brand(text: str, slug: str) -> None:
    assert brand(text) == slug


def test_keys() -> None:
    assert make_key(Family.GOAL, "my sister's wedding") == "goal:sister_wedding"
    assert make_key(Family.EXPECTED_INCOME, "yearly bonus") == make_key(Family.EXPECTED_INCOME, "my bonus")
    assert make_key(Family.RENT_AMOUNT, "anything") == "rent_amount"
    assert make_key(Family.SUBSCRIPTION, "Spotify") == "subscription:spotify"
    with pytest.raises(ValueError):
        make_key(Family.GOAL, "")


def test_employer_name_drops_bank_wording() -> None:
    assert payee_name("NEFT CR-LUMEN ANALYTICS PVT LTD-SALARY JUL") == "Lumen Analytics"
    assert payee_name("SAL CR NORTHSTAR RETAIL") == "Northstar Retail"


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("rent goes up to 32k from January", [32_000]),
        ("about 2 lakh for it", [200_000]),
        ("salary goes up to 1.1 lakh", [110_000]),
        ("I'll need 2 lacs", [200_000]),
        ("₹1,42,038 left", [142_038]),
        ("comes on the 7th now", []),
        ("14 EMIs left", [14]),
    ],
)
def test_amounts_in_chat(text: str, values: list[float]) -> None:
    assert numbers_in(text) == values


def test_rupees_uses_indian_grouping() -> None:
    assert rupees(14_203_800) == "₹1,42,038"
    assert rupees(1_358_267) == "₹13,582.67"
    assert rupees(-50_000) == "-₹500"


def phrase(**given: object) -> WhenPhrase:
    blank = dict.fromkeys(("unit", "n", "day", "month", "year", "tense"))
    return WhenPhrase.model_validate({**blank, **given})


@pytest.mark.parametrize(
    ("given", "said_on", "expected"),
    [
        ({"kind": "month", "month": 1, "tense": "future"}, date(2026, 12, 14), date(2027, 1, 1)),
        ({"kind": "month", "month": 8, "tense": "past"}, date(2026, 12, 14), date(2026, 8, 1)),
        ({"kind": "month", "month": 12, "tense": "past"}, date(2027, 1, 5), date(2026, 12, 1)),
        ({"kind": "relative", "unit": "week", "n": -1}, date(2026, 10, 20), date(2026, 10, 13)),
        ({"kind": "relative", "unit": "month", "n": 1}, date(2026, 10, 10), date(2026, 11, 1)),
        ({"kind": "none"}, date(2026, 10, 10), None),
        # a small model often leaves the tense out, or fills in this year
        ({"kind": "month", "month": 1}, date(2026, 12, 14), date(2027, 1, 1)),
        ({"kind": "month", "month": 8}, date(2026, 12, 14), date(2026, 8, 1)),
        ({"kind": "month", "month": 1, "year": 2026, "tense": "future"}, date(2026, 12, 14), date(2027, 1, 1)),
    ],
)
def test_date_phrases(given: dict[str, object], said_on: date, expected: date | None) -> None:
    assert resolve_when(phrase(**given), said_on) == expected


def period(**given: object) -> PeriodSpec:
    blank = dict.fromkeys(("year", "month", "day", "end_year", "end_month", "n"))
    return PeriodSpec.model_validate({**blank, **given})


def test_period_never_reaches_past_as_of() -> None:
    december = resolve_period(period(kind="month", month=12, year=2026), date(2026, 12, 20), date(2026, 7, 1))
    assert december == Period(date(2026, 12, 1), date(2026, 12, 20), cut_short=True)
    october = resolve_period(period(kind="month", month=10), date(2026, 12, 20), date(2026, 7, 1))
    assert october == Period(date(2026, 10, 1), date(2026, 10, 31))
    assert len(resolve_period(period(kind="last_n_months", n=3), date(2026, 12, 20), date(2026, 7, 1)).months()) == 3


def claim(key: str) -> Evidence:
    return Evidence(
        key=key,
        value=1,
        origin=FactType.STATED,
        effective_from=date(2026, 9, 1),
        recorded_at=datetime(2026, 9, 1, 9),
        source=("C01#1",),
        confidence=0.8,
    )


def test_reset_keeps_markers_and_nothing_else() -> None:
    store = Store()
    store.add_claims("U1", [claim("rent_amount"), claim("employer")])
    store.delete_claims("U1", ["employer"])
    assert [c.key for c in store.claims("U1")] == ["rent_amount"]

    first = Marker(
        user_id="U1",
        families=(Family.EMI,),
        subject_hash="abc",
        label="personal loan",
        requested_at=datetime(2026, 11, 20),
    )
    store.add_marker(first)
    store.add_marker(first.model_copy(update={"requested_at": datetime(2026, 11, 21)}))
    store.reset_replay()
    assert store.claims("U1") == []
    assert store.markers("U1") == [first]
    assert store.markers("U2") == []


def test_deleted_claims_leave_no_trace_in_the_file(tmp_path: Path) -> None:
    path = tmp_path / "memory.db"
    store = Store(path)
    store.add_claims("U1", [claim("loan:unusualname")])
    assert b"unusualname" in path.read_bytes()
    store.delete_claims("U1", ["loan:unusualname"])
    store.close()
    assert b"unusualname" not in path.read_bytes()
