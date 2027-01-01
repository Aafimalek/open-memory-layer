"""How one fact moves through its versions as payments and claims arrive."""

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta

from memory_layer.models import Evidence, FactType, MemoryRecord, Op, Status, Value
from memory_layer.project import project

Payment = tuple[date, Value]


def runs(key: str, payments: Iterable[Payment], until: date) -> list[Evidence]:
    """What the bank shows by `until`: one piece of evidence per run of equal payments."""
    found: list[Evidence] = []
    for day, value in payments:
        if day > until:
            break
        ref = (f"T-{key}-{day}",)
        last = found[-1] if found else None
        if last and last.value == value:
            found[-1] = last.model_copy(
                update={"last_seen": day, "recorded_at": midnight(day), "source": last.source + ref}
            )
        else:
            found.append(
                Evidence(
                    key=key,
                    value=value,
                    origin=FactType.OBSERVED,
                    effective_from=day,
                    last_seen=day,
                    recorded_at=midnight(day),
                    source=ref,
                    confidence=0.9,
                )
            )
    return found


def claim(
    key: str,
    value: Value | None,
    said: date,
    since: date | None = None,
    *,
    changed: bool = False,
    due: date | None = None,
) -> Evidence:
    """Something the user said at 9 in the evening. A claim with no value says the thing ended."""
    return Evidence(
        key=key,
        op=Op.END if value is None else Op.ASSERT,
        value=value,
        origin=FactType.STATED,
        effective_from=since or said,
        recorded_at=datetime.combine(said, time(21)),
        source=(f"C-{said}",),
        confidence=0.8,
        changed=changed,
        due=due,
    )


def midnight(day: date) -> datetime:
    return datetime.combine(day, time())


def view(evidence: list[Evidence], day: date) -> list[MemoryRecord]:
    return project(evidence, [], datetime.combine(day, time(23, 59)))


def brief(records: list[MemoryRecord]) -> list[tuple[Value, str, str]]:
    return [(r.value, r.type.value, r.status.value) for r in records]


def monthly(day: int, value: Value, *months: int) -> list[Payment]:
    return [(date(2031, month, day), value) for month in months]


RENT = monthly(4, 17_500, 3, 4, 5)


def test_a_new_rent_amount_closes_the_old_version() -> None:
    day = date(2031, 7, 10)
    old, new = view(runs("rent_amount", RENT + monthly(4, 19_000, 6, 7), day), day)
    assert (old.value, old.status, old.valid_from, old.valid_to) == (
        17_500,
        Status.SUPERSEDED,
        date(2031, 3, 4),
        date(2031, 6, 3),
    )
    assert (new.value, new.status, new.valid_from, new.valid_to) == (19_000, Status.CURRENT, date(2031, 6, 4), None)
    assert len(old.source) == 3
    assert len(new.source) == 2


def test_agreement_adds_a_source_and_no_record() -> None:
    day = date(2031, 5, 20)
    bank = runs("rent_amount", RENT, day)
    [before] = view(bank, day)
    [after] = view([*bank, claim("rent_amount", 17_400, day)], day)
    assert after.value == 17_500
    assert after.type is FactType.OBSERVED
    assert after.source == (*before.source, "C-2031-05-20")
    assert before.confidence < after.confidence <= 0.99


def test_a_claim_supports_the_version_that_was_live_when_it_was_said() -> None:
    day = date(2031, 6, 20)
    bank = runs("rent_amount", RENT + monthly(4, 19_000, 6), day)
    old, new = view([*bank, claim("rent_amount", 17_500, date(2031, 4, 9))], day)
    assert "C-2031-04-09" in old.source
    assert new.status is Status.CURRENT
    assert "C-2031-04-09" not in new.source


def test_an_announced_rise_waits_then_takes_over_then_is_confirmed() -> None:
    payments = [*RENT, *monthly(4, 19_000, 6)]
    rise = claim("rent_amount", 19_000, date(2031, 5, 12), date(2031, 6, 1), changed=True)

    def on(day: date) -> list[MemoryRecord]:
        return view([*runs("rent_amount", payments, day), rise], day)

    now, ahead = on(date(2031, 5, 31))
    assert (now.value, now.status, now.valid_to) == (17_500, Status.CURRENT, None)
    assert (ahead.value, ahead.status, ahead.valid_from) == (19_000, Status.SCHEDULED, date(2031, 6, 1))

    old, new = on(date(2031, 6, 2))
    assert (old.status, old.valid_to) == (Status.SUPERSEDED, date(2031, 5, 31))
    assert (new.type, new.status) == (FactType.STATED, Status.CURRENT)

    old, new = on(date(2031, 6, 4))
    assert brief([old, new]) == [(17_500, "observed", "superseded"), (19_000, "observed", "current")]
    assert new.source == ("T-rent_amount-2031-06-04", "C-2031-05-12")


def test_a_later_plan_replaces_an_earlier_one() -> None:
    day = date(2031, 5, 25)
    first = claim("rent_amount", 19_000, date(2031, 5, 12), date(2031, 7, 1), changed=True)
    moved = claim("rent_amount", 19_000, date(2031, 5, 20), date(2031, 8, 1), changed=True)
    records = view([*runs("rent_amount", RENT, day), first, moved], day)
    assert [(r.status, r.valid_from) for r in records] == [
        (Status.CURRENT, date(2031, 3, 4)),
        (Status.SUPERSEDED, date(2031, 7, 1)),
        (Status.SCHEDULED, date(2031, 8, 1)),
    ]


def test_restating_the_current_amount_leaves_a_plan_alone() -> None:
    day = date(2031, 5, 25)
    rise = claim("rent_amount", 19_000, date(2031, 5, 12), date(2031, 7, 1), changed=True)
    records = view([*runs("rent_amount", RENT, day), rise, claim("rent_amount", 17_500, day)], day)
    assert brief(records) == [(17_500, "observed", "current"), (19_000, "stated", "scheduled")]


def test_a_new_employer_announced_ahead_is_confirmed_by_a_fuller_name() -> None:
    pay = [*monthly(28, "Tarang Foods", 3, 4, 5), (date(2031, 7, 6), "Meghdoot Robotics Labs")]
    joining = claim("employer", "Meghdoot Robotics", date(2031, 5, 15), date(2031, 6, 1), changed=True)

    def on(day: date) -> list[MemoryRecord]:
        return view([*runs("employer", pay, day), joining], day)

    assert brief(on(date(2031, 5, 30))) == [
        ("Tarang Foods", "observed", "current"),
        ("Meghdoot Robotics", "stated", "scheduled"),
    ]
    assert brief(on(date(2031, 6, 20))) == [
        ("Tarang Foods", "observed", "superseded"),
        ("Meghdoot Robotics", "stated", "current"),
    ]
    old, new = on(date(2031, 7, 6))
    assert (old.status, old.valid_to) == (Status.SUPERSEDED, date(2031, 7, 5))
    assert (new.value, new.type, new.status) == ("Meghdoot Robotics Labs", FactType.OBSERVED, Status.CURRENT)


def test_cash_rent_with_no_rows_is_simply_what_the_user_said() -> None:
    first = claim("rent_amount", 14_000, date(2031, 4, 2))
    [only] = view([first], date(2031, 4, 2))
    assert (only.type, only.status, only.valid_from) == (FactType.STATED, Status.CURRENT, date(2031, 4, 2))

    records = view([first, claim("rent_amount", 15_500, date(2031, 6, 2))], date(2031, 6, 2))
    assert brief(records) == [(14_000, "stated", "superseded"), (15_500, "stated", "current")]
    assert records[0].valid_to == date(2031, 6, 1)


def lapse(key: str, due: date, origin: FactType = FactType.INFERRED) -> Evidence:
    return Evidence(
        key=key,
        op=Op.END,
        value=None,
        origin=origin,
        effective_from=due,
        recorded_at=midnight(due),
        source=("T-last",),
        confidence=0.6,
    )


def test_payments_that_stop_without_a_word_are_an_inferred_end() -> None:
    key, day = "subscription:tidalwave", date(2031, 6, 25)
    bank = runs(key, monthly(9, 249, 3, 4, 5), day)
    old, gone = view([*bank, lapse(key, date(2031, 6, 9))], day)
    assert (old.status, old.valid_to) == (Status.SUPERSEDED, date(2031, 6, 9))
    assert (gone.value, gone.type, gone.status, gone.confidence) == (
        "cancelled",
        FactType.INFERRED,
        Status.CANCELLED,
        0.6,
    )


def test_a_stated_end_leaves_no_inferred_record() -> None:
    key, day = "subscription:tidalwave", date(2031, 6, 25)
    bank = [*runs(key, monthly(9, 249, 3, 4, 5), day), lapse(key, date(2031, 6, 9))]
    for said in (date(2031, 5, 30), date(2031, 6, 22)):
        assert brief(view([*bank, claim(key, None, said)], day)) == [
            (249, "observed", "superseded"),
            ("cancelled", "stated", "cancelled"),
        ]


def test_goals_are_current_and_expected_income_starts_on_its_day() -> None:
    said, due = date(2031, 4, 2), date(2031, 6, 1)
    bonus = claim("expected_income:bonus", 80_000, said, due, due=due)
    goal = claim("goal:scooter", 95_000, said, due=due)
    assert [(r.key, r.status, r.due) for r in view([bonus, goal], date(2031, 5, 31))] == [
        ("expected_income:bonus", Status.SCHEDULED, due),
        ("goal:scooter", Status.CURRENT, due),
    ]
    assert [r.status for r in view([bonus, goal], due)] == [Status.CURRENT, Status.CURRENT]


def test_money_left_needs_salary_an_emi_and_no_dispute() -> None:
    day = date(2031, 5, 28)
    salary = runs("salary_amount", monthly(1, 72_000, 3, 4, 5), day)
    loan = runs("emi:dhruva", monthly(6, 9_500, 3, 4, 5), day)
    rent = runs("rent_amount", RENT, day)

    [left] = [r for r in view(salary + loan + rent, day) if r.type is FactType.INFERRED]
    assert (left.key, left.value, left.confidence) == ("other:money_left_after_emis", 45_000, 0.6)
    assert left.derived_from == ("emi:dhruva", "rent_amount", "salary_amount")
    assert set(left.source) == {ref for e in salary + loan + rent for ref in e.source}

    def figure(evidence: list[Evidence]) -> list[Value]:
        return [r.value for r in view(evidence, day) if r.type is FactType.INFERRED]

    assert figure(salary + loan) == [62_500]
    assert figure(salary + rent) == []
    assert figure([*salary, *loan, *rent, claim("rent_amount", 21_000, day)]) == []


def test_moving_forward_day_by_day_never_loses_a_version() -> None:
    """Every rule in one life: rises, moves, closures, disputes, corrections, and a return."""
    bank = {
        "rent_amount": [*RENT, *monthly(4, 19_000, 6, 7, 8)],
        "employer": [*monthly(28, "Tarang Foods", 3, 4, 5), *monthly(7, "Meghdoot", 7, 8)],
        "credit_card:vela": monthly(15, "active", 3, 4, 5, 6, 7),
        "subscription:tidalwave": [*monthly(9, 249, 3, 4, 5), *monthly(9, 299, 7, 8)],
    }
    claims = [
        claim("rent_amount", 17_500, date(2031, 3, 20)),
        claim("rent_amount", 19_000, date(2031, 5, 12), date(2031, 6, 1), changed=True),
        claim("rent_amount", 25_000, date(2031, 7, 3)),
        claim("rent_amount", 19_000, date(2031, 7, 30)),
        claim("employer", "Meghdoot", date(2031, 5, 15), date(2031, 6, 1), changed=True),
        claim("credit_card:vela", None, date(2031, 5, 20)),
        claim("credit_card:vela", None, date(2031, 7, 20)),
        claim("subscription:tidalwave", None, date(2031, 5, 25), date(2031, 6, 1)),
        claim("location_city", "Kochi", date(2031, 4, 1)),
        claim("location_city", "Nagpur", date(2031, 6, 15), date(2031, 7, 1), changed=True),
    ]
    seen: set[tuple[str, Value]] = set()
    for offset in range(200):
        day = date(2031, 3, 1) + timedelta(days=offset)
        records = view([e for key, paid in bank.items() for e in runs(key, paid, day)] + claims, day)
        versions = {(r.key, r.value) for r in records}
        assert seen <= versions, day
        seen = versions
        for key in {r.key for r in records}:
            live = [r.status for r in records if r.key == key]
            assert live.count(Status.CURRENT) <= 1, (day, key)
            assert not (Status.CURRENT in live and Status.CONFLICT in live), (day, key)
        assert all(r.valid_to is None or (r.valid_from and r.valid_from <= r.valid_to) for r in records)
    assert len(seen) == 12  # rent 3, employer 2, card 2, subscription 3, city 2


def test_order_of_evidence_does_not_matter() -> None:
    day = date(2031, 6, 20)
    evidence = [
        *runs("rent_amount", RENT + monthly(4, 19_000, 6), day),
        claim("rent_amount", 19_000, date(2031, 5, 12), date(2031, 6, 1), changed=True),
        claim("rent_amount", 21_000, date(2031, 6, 10)),
    ]
    assert view(evidence, day) == view(evidence[::-1], day)
