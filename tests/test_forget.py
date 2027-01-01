"""Forgetting removes a topic everywhere, keeps it gone, and touches nothing else."""

from datetime import date, datetime, time

import pytest

from memory_layer import forget as forgetting
from memory_layer.forget import forget, refresh
from memory_layer.ledger import Store
from memory_layer.models import Category, Evidence, FactType, Op, Transaction, Value
from memory_layer.naming import brand, make_key, split_key
from memory_layer.project import MONEY_LEFT

AT = datetime(2029, 9, 20, 18, 30)
HOME, PERSONAL = "emi:aarohan", "emi:kestrel"
FAMILY_OF = {
    Category.SALARY: "salary_amount",
    Category.RENT: "rent_amount",
    Category.EMI: "emi",
    Category.SUBSCRIPTION: "subscription",
    Category.CARD_PAYMENT: "credit_card",
}
BANK = [
    (1, "NEFT CR-PRISMA TEXTILES LTD-SALARY", 64_000, Category.SALARY),
    (3, "UPI/HARISH/RENT", 11_000, Category.RENT),
    (5, "AAROHAN HOME LOAN EMI", 16_000, Category.EMI),
    (6, "ACH DR KESTREL CAPITAL PL EMI", 4_200, Category.EMI),
    (9, "UPI/IRONLEAF GYM/MEMBERSHIP", 900, Category.SUBSCRIPTION),
    (12, "WAVEBOX SUBSCRIPTION", 199, Category.SUBSCRIPTION),
]


def rows(user: str) -> list[Transaction]:
    return [
        Transaction(
            txn_id=f"{user}-{month}-{day}",
            user_id=user,
            date=date(2029, month, day),
            description=text,
            amount_paise=rupees * 100,
            direction="credit" if category is Category.SALARY else "debit",
            balance_paise=0,
            category=category,
            payee=brand(text),
        )
        for month in (7, 8, 9)
        for day, text, rupees, category in BANK
    ]


def observe(seen: list[Transaction], as_of: date) -> list[Evidence]:
    """One fact per category and payee. Enough to test forgetting without the real detector."""
    found: dict[str, Evidence] = {}
    for row in seen:
        family = FAMILY_OF[row.category or Category.OTHER]
        key = f"{family}:{row.payee}" if family in ("emi", "subscription", "credit_card") else family
        old = found.get(key)
        label = {HOME: "home loan", PERSONAL: "personal loan"}.get(key, "")
        found[key] = Evidence(
            key=key,
            value=row.amount_paise // 100,
            origin=FactType.OBSERVED,
            effective_from=old.effective_from if old else row.date,
            last_seen=row.date,
            recorded_at=datetime.combine(row.date, time()),
            source=(*(old.source if old else ()), row.txn_id),
            confidence=0.95,
            label=label,
        )
    return list(found.values())


def told(turn: str, key: str, value: Value | None) -> Evidence:
    return Evidence(
        key=key,
        op=Op.END if value is None else Op.ASSERT,
        value=value,
        origin=FactType.STATED,
        effective_from=date(2029, 8, 10),
        recorded_at=datetime(2029, 8, 10, 20),
        source=(turn,),
        confidence=0.8,
    )


CLAIMS = [
    told("C1#1", "emi_remaining:kestrel", 14),
    told("C1#2", "emi_remaining:aarohan", 160),
    told("C1#3", "home_loan_payer", "self (user pays the full EMI)"),
    told("C1#4", "goal:brother_graduation", 45_000),
    told("C1#5", "plan:prepay_kestrel", "prepay early"),
    told("C1#6", "employer", "Prisma Textiles"),
    told("C1#7", "location_city", "Kochi"),
]


def fill(store: Store) -> None:
    store.add_transactions(rows("P") + rows("Q"))
    for user in ("P", "Q"):
        for number, item in enumerate(CLAIMS):
            store.add_claims(user, [item.model_copy(update={"source": (f"{user}{number}#1",)})])


@pytest.fixture(autouse=True)
def simple_detector(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(forgetting, "observe", observe)


@pytest.fixture
def store() -> Store:
    store = Store()
    fill(store)
    refresh(store, "P", AT)
    refresh(store, "Q", AT)
    return store


def keys(store: Store, user: str = "P") -> set[str]:
    return {r.key for r in store.records(user)}


def test_forgetting_a_loan_removes_claims_facts_and_the_derived_figure(store: Store) -> None:
    before = keys(store)
    assert {PERSONAL, HOME, MONEY_LEFT} <= before

    result = forget(store, "P", "everything about my personal loan", AT)

    gone = {PERSONAL, "emi_remaining:kestrel", "plan:prepay_kestrel"}
    assert result == forgetting.ForgetResult(True, "personal loan and plan", tuple(sorted(gone)))
    assert keys(store) == before - gone - {MONEY_LEFT}
    assert not gone & {c.key for c in store.claims("P")}
    assert "kestrel" not in "".join(r.model_dump_json() for r in store.records("P"))


def test_another_user_keeps_the_same_loan(store: Store) -> None:
    before = store.records("Q")
    forget(store, "P", "personal loan", AT)
    assert refresh(store, "Q", AT) == before


def test_a_forgotten_topic_stays_gone_on_the_next_run(store: Store) -> None:
    forget(store, "P", "personal loan", AT)
    after = store.records("P")
    store.reset_replay()
    fill(store)
    assert refresh(store, "P", AT) == after


def test_asking_twice_changes_nothing(store: Store) -> None:
    forget(store, "P", "personal loan", AT)
    records, markers = store.records("P"), store.markers("P")
    assert forget(store, "P", "personal loan", datetime(2029, 9, 20, 19)).matched
    assert (store.records("P"), store.markers("P")) == (records, markers)


@pytest.mark.parametrize("topic", ["my brother's graduation", "my goal"])
def test_asking_again_is_matched_even_when_only_the_marker_is_left(store: Store, topic: str) -> None:
    assert forget(store, "P", "my brother's graduation goal", AT).keys == ("goal:brother_graduation",)
    assert forget(store, "P", topic, AT) == forgetting.ForgetResult(True, "goal", ())


@pytest.mark.parametrize("topic", ["it", "forget it", "that please", "everything", "", "falcon loan", "my car loan"])
def test_a_topic_that_names_nothing_we_know_changes_nothing(store: Store, topic: str) -> None:
    before = store.records("P")
    assert forget(store, "P", topic, AT) == forgetting.ForgetResult(False, "", ())
    assert store.records("P") == before
    assert store.markers("P") == []


@pytest.mark.parametrize(
    ("topic", "gone"),
    [
        ("personal loan EMI amount and how many are left", {PERSONAL, "emi_remaining:kestrel", "plan:prepay_kestrel"}),
        ("the Kestrel Finserv loan", {PERSONAL, "emi_remaining:kestrel", "plan:prepay_kestrel"}),
        ("my housing loan", {HOME, "emi_remaining:aarohan", "home_loan_payer"}),
        ("salary", {"salary_amount"}),
        ("my monthly income", {"salary_amount"}),
        ("the rent I pay to Harish", {"rent_amount"}),
        ("my gym", {"subscription:ironleaf"}),
        ("Wavebox family pack", {"subscription:wavebox"}),
        ("my subscriptions", {"subscription:ironleaf", "subscription:wavebox"}),
        ("where I work, my employer", {"employer"}),
        ("which city I live in", {"location_city"}),
    ],
)
def test_topics_reach_the_right_facts(store: Store, topic: str, gone: set[str]) -> None:
    before = keys(store)
    result = forget(store, "P", topic, AT)
    assert set(result.keys) == gone
    assert before - keys(store) - {MONEY_LEFT} == gone


def test_two_loans_from_one_lender_are_told_apart(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    def two_loans(seen: list[Transaction], as_of: date) -> list[Evidence]:
        found = {e.key: e for e in observe(seen, as_of)}
        car = found[PERSONAL].model_copy(update={"key": f"{PERSONAL}_2", "label": "car loan", "source": ()})
        return [*found.values(), car]

    monkeypatch.setattr(forgetting, "observe", two_loans)
    assert forget(store, "P", "car loan", AT).keys == (f"{PERSONAL}_2", "plan:prepay_kestrel")
    assert PERSONAL in {r.key for r in refresh(store, "P", AT)}


def test_markers_hold_general_words_only(store: Store) -> None:
    for topic in ("kestrel loan of 4200", "harish rent", "ironleaf", "prisma textiles", "brother graduation", "kochi"):
        assert forget(store, "P", topic, AT).matched
    stored = " ".join(m.model_dump_json() for m in store.markers("P")).lower()
    private = {split_key(k)[1] for k in (PERSONAL, make_key(split_key("subscription:x")[0], "Ironleaf"))}
    for word in private | {"harish", "prisma", "textiles", "graduation", "kochi", "4200"}:
        assert word not in stored
    assert {m.label for m in store.markers("P")} >= {"personal loan", "rent", "gym subscription", "job", "goal", "city"}


def test_the_same_request_on_the_next_run_removes_nothing_more() -> None:
    """With "goa trip" already gone, "trip" must not become the nearest match."""
    store = Store()
    left = []
    for _ in range(2):
        store.reset_replay()
        store.add_claims("P", [told("C1#1", "goal:goa_trip", 40_000), told("C1#2", "goal:trip", 90_000)])
        store.delete_claims("P", [k for k in ("goal:goa_trip",) if store.markers("P")])
        forgetting.forget(store, "P", "goa trip", datetime(2029, 8, 11, 10))
        left.append({r.key for r in refresh(store, "P", datetime(2029, 8, 12, 10))})
    assert left == [{"goal:trip"}, {"goal:trip"}]


@pytest.mark.parametrize(
    "requests",
    [
        ["personal loan", "EMI amount and how many are left"],
        ["personal loan, including the EMI amount"],
        ["the EMI amount and everything about my personal loan"],
    ],
)
def test_the_emi_amount_means_the_loan_just_named_and_not_every_loan(store: Store, requests: list[str]) -> None:
    for request in requests:
        assert forgetting.forget_all_in(store, "P", request, AT)
    assert PERSONAL not in keys(store)
    assert HOME in keys(store)


def test_one_request_can_name_several_topics(store: Store) -> None:
    forgetting.forget_all_in(store, "P", "my personal loan and my rent", AT)
    assert not {PERSONAL, "rent_amount"} & keys(store)
    assert HOME in keys(store)
    forgetting.forget_all_in(store, "P", "all my loans", AT)
    assert HOME not in keys(store)
