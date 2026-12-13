"""The itinerary's derived warnings and ordering positions, as pure functions (US-04)."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from travel_planner.trips.itinerary import (
    Category,
    Item,
    Warning,
    estimated_total,
    position_between,
    warnings,
)

LISBON = timezone(timedelta(hours=1))
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
START, END = date(2027, 4, 10), date(2027, 4, 13)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 4, day, hour, minute, tzinfo=LISBON)


def _item(
    category: Category,
    starts_at: datetime,
    ends_at: datetime,
    *,
    price: str = "100.00",
    available: bool = True,
    valid_until: datetime = NOW + timedelta(minutes=15),
    title: str | None = None,
) -> Item:
    return Item(
        id=uuid.uuid4(),
        offer_id=f"offer-{uuid.uuid4().hex[:6]}",
        provider_id="supplier-a",
        category=category,
        title=title or category,
        description="-",
        destination="Lisbon",
        origin=None,
        starts_at=starts_at,
        ends_at=ends_at,
        travelers=2,
        price=Decimal(price),
        revision="r1",
        available=available,
        valid_until=valid_until,
        restrictions=(),
        quoted_at=NOW,
        position=Decimal(1),
        version=1,
        updated_at=NOW,
        updated_by=uuid.uuid4(),
    )


def _whole_stay() -> Item:
    return _item("accommodation", _at(10, 15), _at(13, 11))


def _flight() -> Item:
    return _item("transport", _at(10, 7), _at(10, 10))


def _warnings(items: list[Item], budget: str = "5000.00", now: datetime = NOW) -> list[Warning]:
    return warnings(items, start_date=START, end_date=END, budget=Decimal(budget), now=now)


def _codes(items: list[Item], budget: str = "5000.00") -> list[str]:
    return [warning.code for warning in _warnings(items, budget)]


def test_a_complete_plan_has_no_warnings() -> None:
    tour = _item("activity", _at(11, 10), _at(11, 13))

    assert _warnings([_flight(), _whole_stay(), tour]) == []


def test_an_empty_itinerary_lacks_accommodation_and_transport() -> None:
    found = _warnings([])

    assert [warning.code for warning in found] == ["night_without_accommodation", "no_transport"]
    assert found[0].details == {"from": "2027-04-10", "to": "2027-04-12"}
    assert "3 nights from 2027-04-10 to 2027-04-12" in found[0].message


def test_uncovered_nights_are_reported_as_ranges() -> None:
    middle = _item("accommodation", _at(11, 15), _at(12, 11))

    found = [w for w in _warnings([_flight(), middle]) if w.code == "night_without_accommodation"]

    assert [w.details for w in found] == [
        {"from": "2027-04-10", "to": "2027-04-10"},
        {"from": "2027-04-12", "to": "2027-04-12"},
    ]
    assert found[0].message == "No accommodation for the night of 2027-04-10."


def test_a_one_day_trip_needs_no_accommodation() -> None:
    found = warnings([_flight()], start_date=START, end_date=START, budget=Decimal(500), now=NOW)

    assert found == []


@pytest.mark.parametrize(
    ("first", "second", "conflict"),
    [
        ("transport", "activity", True),
        ("activity", "activity", True),
        ("transport", "transport", True),
        ("accommodation", "accommodation", True),
        # An accommodation spans what happens during the stay (Q-007).
        ("accommodation", "activity", False),
        ("accommodation", "transport", False),
    ],
)
def test_which_overlapping_categories_conflict(
    first: Category, second: Category, conflict: bool
) -> None:
    one = _item(first, _at(11, 9), _at(11, 12), title="One")
    other = _item(second, _at(11, 11), _at(11, 14), title="Other")

    found = [w for w in _warnings([one, other, _flight()]) if w.code == "schedule_overlap"]

    assert [set(w.item_ids) for w in found] == ([{one.id, other.id}] if conflict else [])


def test_one_ending_when_the_next_starts_is_not_a_conflict() -> None:
    morning = _item("activity", _at(11, 9), _at(11, 12))
    afternoon = _item("activity", _at(11, 12), _at(11, 15))
    first_stay = _item("accommodation", _at(10, 15), _at(11, 11))
    second_stay = _item("accommodation", _at(11, 11), _at(13, 11))

    assert _warnings([_flight(), morning, afternoon, first_stay, second_stay]) == []


def test_overlaps_compare_instants_across_time_zones() -> None:
    # 12:00 in Lisbon (+01:00) is 11:00 UTC: the same instant the UTC item ends.
    lisbon = _item("activity", _at(11, 12), _at(11, 14))
    utc = _item(
        "transport", datetime(2027, 4, 11, 9, tzinfo=UTC), datetime(2027, 4, 11, 11, tzinfo=UTC)
    )

    assert "schedule_overlap" not in _codes([lisbon, utc, _whole_stay()])


def test_an_expired_price_and_an_unavailable_offer_are_flagged() -> None:
    expired = _item("activity", _at(11, 10), _at(11, 12), valid_until=NOW)
    gone = _item("activity", _at(12, 10), _at(12, 12), available=False, valid_until=NOW)

    found = _warnings([_flight(), _whole_stay(), expired, gone])

    # Valid until is exclusive, as in the provider contract; unavailable wins over expired.
    assert [(w.code, w.item_ids) for w in found] == [
        ("price_expired", (expired.id,)),
        ("offer_unavailable", (gone.id,)),
    ]


def test_an_item_outside_the_trip_dates_is_flagged_by_its_local_date() -> None:
    # 23:30 on the last day in Lisbon is already the next day in UTC, but still inside.
    late = _item("activity", _at(13, 21), _at(13, 23, 30))
    early = _item("transport", _at(9, 20), _at(9, 23))

    found = [w for w in _warnings([_whole_stay(), late, early]) if w.code == "outside_trip_dates"]

    assert [w.item_ids for w in found] == [(early.id,)]


def test_the_estimated_total_is_exact_and_compared_with_the_budget() -> None:
    items = [
        _item("transport", _at(10, 7), _at(10, 10), price="0.10"),
        _item("accommodation", _at(10, 15), _at(13, 11), price="0.20"),
    ]

    assert estimated_total(items) == Decimal("0.30")
    assert estimated_total([]) == Decimal("0.00")
    assert _codes(items, budget="0.30") == []
    over = _warnings(items, budget="0.29")
    assert [w.code for w in over] == ["over_budget"]
    assert "0.01 USD over" in over[0].message


def test_positions_at_the_ends_and_between_neighbours() -> None:
    assert position_between(None, None) == Decimal(1)
    assert position_between(Decimal(3), None) == Decimal(4)
    assert position_between(None, Decimal(3)) == Decimal(2)
    assert position_between(Decimal(1), Decimal(2)) == Decimal("1.5")


def test_the_same_gap_can_be_split_hundreds_of_times_without_collisions() -> None:
    low, high = Decimal(1), Decimal(2)

    for _ in range(300):
        middle = position_between(low, high)
        assert low < middle < high
        high = middle
