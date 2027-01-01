"""When the bank and the user disagree, both sides stay and both say so."""

from datetime import date, datetime, time

from memory_layer.models import Evidence, FactType, MemoryRecord, Op, Status, Value
from memory_layer.project import project

CARD = "credit_card:vela"


def bank(key: str, value: Value, *days: date) -> Evidence:
    return Evidence(
        key=key,
        value=value,
        origin=FactType.OBSERVED,
        effective_from=days[0],
        last_seen=days[-1],
        recorded_at=datetime.combine(days[-1], time()),
        source=tuple(f"T-{day}" for day in days),
        confidence=0.95,
    )


def said(key: str, value: Value | None, on: date, since: date | None = None, *, changed: bool = False) -> Evidence:
    """No value means the user said it ended."""
    return Evidence(
        key=key,
        op=Op.END if value is None else Op.ASSERT,
        value=value,
        origin=FactType.STATED,
        effective_from=since or on,
        recorded_at=datetime.combine(on, time(9)),
        source=(f"C-{on}",),
        confidence=0.8,
        changed=changed,
    )


def view(day: date, *evidence: Evidence) -> list[MemoryRecord]:
    return project(list(evidence), [], datetime.combine(day, time(23, 59)))


def brief(records: list[MemoryRecord]) -> list[tuple[Value, str, str]]:
    return [(r.value, r.type.value, r.status.value) for r in records]


def test_a_closure_is_believed_until_a_later_payment_arrives() -> None:
    march, april, may = date(2030, 3, 11), date(2030, 4, 11), date(2030, 5, 11)
    closure = said(CARD, None, date(2030, 4, 18), date(2030, 4, 8))

    before = view(date(2030, 5, 10), bank(CARD, "active", march, april), closure)
    assert brief(before) == [("active", "observed", "superseded"), ("closed", "stated", "cancelled")]
    assert before[0].valid_to == date(2030, 4, 8)
    assert before[1].valid_from == date(2030, 4, 8)

    after = view(date(2030, 5, 11), bank(CARD, "active", march, april, may), closure)
    assert brief(after) == [("active", "observed", "conflict"), ("closed", "stated", "conflict")]
    assert [r.confidence for r in after] == [0.5, 0.5]
    assert after[0].source == ("T-2030-03-11", "T-2030-04-11", "T-2030-05-11")
    assert after[1].source == ("C-2030-04-18",)


def test_closing_it_again_settles_the_dispute() -> None:
    evidence = [
        bank(CARD, "active", date(2030, 3, 11), date(2030, 5, 11)),
        said(CARD, None, date(2030, 4, 8)),
        said(CARD, None, date(2030, 5, 20)),
    ]
    records = view(date(2030, 6, 30), *evidence)
    assert [(r.value, r.status, r.valid_from) for r in records] == [
        ("active", Status.SUPERSEDED, date(2030, 3, 11)),
        ("closed", Status.SUPERSEDED, date(2030, 4, 8)),
        ("closed", Status.CANCELLED, date(2030, 5, 20)),
    ]


def test_repeating_a_closure_that_holds_adds_only_a_source() -> None:
    evidence = [
        bank(CARD, "active", date(2030, 3, 11)),
        said(CARD, None, date(2030, 4, 8)),
        said(CARD, None, date(2030, 5, 20)),
    ]
    _, closed = view(date(2030, 6, 30), *evidence)
    assert closed.valid_from == date(2030, 4, 8)
    assert closed.source == ("C-2030-04-08", "C-2030-05-20")


def test_a_closure_also_drops_a_planned_change() -> None:
    key = "subscription:tidalwave"
    evidence = [
        bank(key, 249, date(2030, 3, 11)),
        said(key, 399, date(2030, 3, 15), date(2030, 6, 1), changed=True),
        said(key, None, date(2030, 4, 2)),
    ]
    assert brief(view(date(2030, 6, 5), *evidence)) == [
        (249, "observed", "superseded"),
        ("cancelled", "stated", "cancelled"),
        (399, "stated", "superseded"),
    ]


def test_an_end_date_still_ahead_is_scheduled() -> None:
    ending = said(CARD, None, date(2030, 4, 8), date(2030, 7, 1))
    records = view(date(2030, 4, 20), bank(CARD, "active", date(2030, 3, 11), date(2030, 4, 11)), ending)
    assert brief(records) == [("active", "observed", "current"), ("closed", "stated", "scheduled")]
    assert records[0].valid_to is None


def test_a_plain_claim_that_disagrees_keeps_both_sides() -> None:
    evidence = [
        bank("salary_amount", 58_000, date(2030, 3, 1), date(2030, 4, 1)),
        said("salary_amount", 66_000, date(2030, 4, 9)),
    ]
    records = view(date(2030, 4, 9), *evidence)
    assert brief(records) == [(58_000, "observed", "conflict"), (66_000, "stated", "conflict")]
    assert {r.confidence for r in records} == {0.5}


def test_agreeing_with_the_bank_later_resolves_it() -> None:
    evidence = [
        bank("salary_amount", 58_000, date(2030, 3, 1), date(2030, 4, 1)),
        said("salary_amount", 66_000, date(2030, 4, 9)),
        said("salary_amount", 58_000, date(2030, 4, 20)),
    ]
    records = view(date(2030, 4, 20), *evidence)
    assert brief(records) == [(58_000, "observed", "current"), (66_000, "stated", "superseded")]
    assert "C-2030-04-20" in records[0].source
    assert records[1].valid_to == date(2030, 4, 19)


def test_a_rise_that_payments_do_not_show_is_a_conflict() -> None:
    rise = said("rent_amount", 13_200, date(2030, 4, 20), date(2030, 5, 1), changed=True)
    march, april, may = date(2030, 3, 3), date(2030, 4, 3), date(2030, 5, 3)

    reached = view(date(2030, 5, 2), bank("rent_amount", 12_000, march, april), rise)
    assert brief(reached) == [(12_000, "observed", "superseded"), (13_200, "stated", "current")]

    paid_old_amount = view(date(2030, 5, 3), bank("rent_amount", 12_000, march, april, may), rise)
    assert brief(paid_old_amount) == [(12_000, "observed", "conflict"), (13_200, "stated", "conflict")]


def test_a_rise_worded_without_change_still_waits_for_a_payment() -> None:
    rise = said("rent_amount", 13_200, date(2030, 4, 20), date(2030, 5, 1))
    records = view(date(2030, 5, 2), bank("rent_amount", 12_000, date(2030, 4, 3)), rise)
    assert brief(records) == [(12_000, "observed", "superseded"), (13_200, "stated", "current")]


def test_the_old_value_said_after_the_bank_moved_on_is_a_conflict() -> None:
    evidence = [
        bank("rent_amount", 12_000, date(2030, 3, 3), date(2030, 4, 3)),
        bank("rent_amount", 13_200, date(2030, 5, 3), date(2030, 6, 3)),
        said("rent_amount", 12_000, date(2030, 3, 9)),
        said("rent_amount", 12_000, date(2030, 6, 9)),
    ]
    assert brief(view(date(2030, 6, 9), *evidence)) == [
        (12_000, "observed", "superseded"),
        (13_200, "observed", "conflict"),
        (12_000, "stated", "conflict"),
    ]
