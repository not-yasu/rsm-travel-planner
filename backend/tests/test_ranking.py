"""How search results are ordered and explained, as a pure function (ADR-0014)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from travel_planner.money import usd
from travel_planner.provider import Category, Offer
from travel_planner.search import Candidate, rank
from travel_planner.trips import Item

LISBON = timezone(timedelta(hours=1))
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)


def _at(day: int, hour: int) -> datetime:
    return datetime(2027, 4, day, hour, tzinfo=LISBON)


TEN, ONE = _at(11, 10), _at(11, 13)


def _offer(
    offer_id: str,
    price: str,
    *,
    category: Category = "activity",
    starts_at: datetime = TEN,
    ends_at: datetime = ONE,
    available: bool = True,
    valid_until: datetime = NOW + timedelta(minutes=15),
) -> Offer:
    return Offer(
        id=offer_id,
        provider_id="supplier-a",
        category=category,
        title=offer_id,
        description="-",
        destination="Lisbon",
        starts_at=starts_at,
        ends_at=ends_at,
        travelers=2,
        price=usd(Decimal(price)),
        revision="r1",
        available=available,
        valid_until=valid_until,
    )


def _item(offer: Offer) -> Item:
    return Item(
        id=uuid.uuid4(),
        offer_id=offer.id,
        provider_id=offer.provider_id,
        category=offer.category,
        title=offer.title,
        description=offer.description,
        destination=offer.destination,
        origin=None,
        starts_at=offer.starts_at,
        ends_at=offer.ends_at,
        travelers=offer.travelers,
        price=offer.amount,
        revision=offer.revision,
        available=True,
        valid_until=offer.valid_until,
        restrictions=(),
        quoted_at=NOW,
        position=Decimal(1),
        version=1,
        updated_at=NOW,
        updated_by=uuid.uuid4(),
    )


def _rank(
    offers: list[Offer], items: list[Item] | None = None, remaining: str = "500.00"
) -> list[Candidate]:
    candidates, _ = rank(offers, items=items or [], remaining_budget=Decimal(remaining), now=NOW)
    return candidates


def _ids(candidates: list[Candidate]) -> list[str]:
    return [candidate.offer.id for candidate in candidates]


def test_cheaper_options_come_first_and_ties_are_broken_by_id() -> None:
    offers = [_offer("c", "90.00"), _offer("b", "70.00"), _offer("a", "90.00")]

    assert _ids(_rank(offers)) == ["b", "a", "c"]
    assert _ids(_rank(list(reversed(offers)))) == ["b", "a", "c"]


def test_an_option_within_the_remaining_budget_comes_before_a_cheaper_looking_one_over_it() -> None:
    fits, over = _offer("fits", "500.00"), _offer("over", "500.01")

    ranked = _rank([over, fits])

    assert _ids(ranked) == ["fits", "over"]
    assert ranked[0].fits_budget
    assert ranked[0].reasons[0] == "fits the remaining budget: 500.00 of 500.00 USD"
    assert not ranked[1].fits_budget
    assert ranked[1].reasons[0] == "over the remaining budget of 500.00 USD by 0.01 USD"


def test_when_the_budget_is_already_used_every_option_says_so() -> None:
    (candidate,) = _rank([_offer("tour", "70.00")], remaining="-12.50")

    assert not candidate.fits_budget
    assert candidate.reasons[0] == "the itinerary already uses the whole budget"


def test_an_option_that_overlaps_the_itinerary_comes_after_one_that_does_not() -> None:
    planned = _item(_offer("sintra", "158.00", starts_at=_at(11, 9), ends_at=_at(11, 17)))
    clash = _offer("tour", "70.00")
    free = _offer("fado", "130.00", starts_at=_at(11, 20), ends_at=_at(11, 23))

    ranked = _rank([clash, free], [planned])

    assert _ids(ranked) == ["fado", "tour"]
    assert ranked[0].conflicts_with == ()
    assert ranked[0].reasons[1] == "no schedule conflict"
    assert ranked[1].conflicts_with == (planned.id,)
    assert ranked[1].reasons[1] == "overlaps with sintra"


def test_fitting_the_budget_matters_more_than_a_schedule_conflict() -> None:
    planned = _item(_offer("sintra", "158.00", starts_at=_at(11, 9), ends_at=_at(11, 17)))
    clash_that_fits = _offer("tour", "70.00")
    free_but_over = _offer("fado", "900.00", starts_at=_at(11, 20), ends_at=_at(11, 23))

    assert _ids(_rank([free_but_over, clash_that_fits], [planned])) == ["tour", "fado"]


def test_an_activity_during_a_stay_is_not_a_conflict_but_two_stays_are() -> None:
    stay = _item(
        _offer(
            "alfama", "420.00", category="accommodation", starts_at=_at(10, 15), ends_at=_at(13, 11)
        )
    )
    other_stay = _offer(
        "belem", "179.00", category="accommodation", starts_at=_at(12, 15), ends_at=_at(14, 11)
    )

    tour, hotel = _rank([_offer("tour", "70.00"), other_stay], [stay])

    assert (tour.offer.id, tour.conflicts_with) == ("tour", ())
    assert (hotel.offer.id, hotel.conflicts_with) == ("belem", (stay.id,))


def test_one_ending_exactly_when_the_next_starts_is_not_a_conflict() -> None:
    morning = _item(_offer("morning", "50.00", starts_at=_at(11, 10), ends_at=_at(11, 13)))

    (candidate,) = _rank(
        [_offer("next", "50.00", starts_at=_at(11, 13), ends_at=_at(11, 15))], [morning]
    )

    assert candidate.conflicts_with == ()


def test_an_option_already_in_the_itinerary_is_listed_last_and_says_so() -> None:
    chosen = _offer("tour", "70.00")

    ranked = _rank(
        [chosen, _offer("fado", "130.00", starts_at=_at(11, 20), ends_at=_at(11, 23))],
        [_item(chosen)],
    )

    assert _ids(ranked) == ["fado", "tour"]
    assert ranked[1].in_itinerary
    # It does not conflict with itself.
    assert ranked[1].reasons == ("already in the itinerary", "no schedule conflict")


def test_unavailable_offers_are_left_out_and_counted() -> None:
    offers = [_offer("gone", "10.00", available=False), _offer("tour", "70.00")]

    candidates, unavailable = rank(offers, items=[], remaining_budget=Decimal(500), now=NOW)

    assert _ids(candidates) == ["tour"]
    assert unavailable == 1


def test_an_expired_quote_is_still_listed_and_flagged() -> None:
    current = _offer("current", "70.00", valid_until=NOW + timedelta(seconds=1))
    expired = _offer("expired", "60.00", valid_until=NOW)

    ranked = _rank([current, expired])

    assert [(candidate.offer.id, candidate.expired) for candidate in ranked] == [
        ("expired", True),
        ("current", False),
    ]
    assert "expired" in ranked[0].reasons[-1]
    assert len(ranked[1].reasons) == 2
