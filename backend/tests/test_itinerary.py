"""Itinerary items over HTTP, against the provider mock running as its own process.

US-04 and US-06; ADR-0009, ADR-0013, ADR-0029. Provider failures are injected through the
mock's control API, never by replacing the application's HTTP client.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from httpx2 import Response
from starlette.testclient import TestClient

from tests.conftest import ProviderMock, SignIn, run_sql, signed_in_clients

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CARLA = "carla@example.test"
DIEGO = "diego@example.test"

# A week in Lisbon for two. Prices are totals for the party (provider-mock/README.md).
TRIP: dict[str, Any] = {
    "name": "Lisbon week",
    "destinations": ["Lisbon"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "travelers": 2,
    "budget": {"amount": "2500.00", "currency": "USD"},
}
HOTEL = "hotel-lis-alfama_20270410_20270413_p2"  # 3 nights, 420.00
HOTEL_REST = "hotel-lis-belem_20270413_20270417_p2"  # 4 nights, 358.00
HOTEL_OVERLAPPING = "hotel-lis-belem_20270412_20270414_p2"
FLIGHT = "flight-a-lon-lis-0710_20270410_p2"
TOUR = "tour-lis-alfama_20270411_p2"  # 10:00 to 13:00, 70.00
SINTRA = "trip-lis-sintra_20270411_p2"  # starts 09:00 the same day
FADO = "show-lis-fado_20270411_p2"  # 20:30 the same day


@pytest.fixture
def sign_in(seeded_database_url: str, provider_mock: ProviderMock) -> Iterator[SignIn]:
    with signed_in_clients(seeded_database_url, **provider_mock.settings) as open_client:
        yield open_client


@pytest.fixture
def trip(sign_in: SignIn) -> dict[str, Any]:
    """Alice's trip, with Bruno as editor and Carla as viewer."""
    alice = sign_in(ALICE)
    response = alice.post("/api/trips", json=TRIP)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    for email, role in ((BRUNO, "editor"), (CARLA, "viewer")):
        shared = alice.post(
            f"/api/trips/{created['id']}/members", json={"email": email, "role": role}
        )
        assert shared.status_code == 200
    return created


def _add(client: TestClient, trip: dict[str, Any], offer_id: str) -> Response:
    return client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": offer_id})


def _added(client: TestClient, trip: dict[str, Any], offer_id: str) -> dict[str, Any]:
    response = _add(client, trip, offer_id)
    assert response.status_code == 201, response.text
    item: dict[str, Any] = response.json()
    return item


def _itinerary(client: TestClient, trip: dict[str, Any]) -> dict[str, Any]:
    response = client.get(f"/api/trips/{trip['id']}/itinerary")
    assert response.status_code == 200, response.text
    itinerary: dict[str, Any] = response.json()
    return itinerary


def _offers(client: TestClient, trip: dict[str, Any]) -> list[str]:
    return [item["offer_id"] for item in _itinerary(client, trip)["items"]]


def _codes(client: TestClient, trip: dict[str, Any]) -> list[str]:
    return [warning["code"] for warning in _itinerary(client, trip)["warnings"]]


def _move(
    client: TestClient, trip: dict[str, Any], item: dict[str, Any], after: dict[str, Any] | None
) -> Response:
    return client.patch(
        f"/api/trips/{trip['id']}/items/{item['id']}",
        json={"after": after["id"] if after else None},
        headers={"If-Match": f'"{item["version"]}"'},
    )


def _remove(client: TestClient, trip: dict[str, Any], item: dict[str, Any]) -> Response:
    return client.delete(
        f"/api/trips/{trip['id']}/items/{item['id']}",
        headers={"If-Match": f'"{item["version"]}"'},
    )


def _refresh(client: TestClient, trip: dict[str, Any], item: dict[str, Any]) -> Response:
    return client.post(f"/api/trips/{trip['id']}/items/{item['id']}/quote")


# --- Adding options ---------------------------------------------------------------------


def test_an_added_offer_carries_the_schedule_and_price_the_provider_quotes(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    bruno = sign_in(BRUNO)

    response = _add(bruno, trip, HOTEL)

    assert response.status_code == 201
    item = response.json()
    offer = provider_mock.offer(HOTEL)
    assert item["offer_id"] == HOTEL
    assert item["title"] == offer["title"]
    assert "Alfama Riverside Hotel" in item["title"]
    assert item["category"] == "accommodation"
    assert item["price"] == offer["price"] == {"amount": "420.00", "currency": "USD"}
    assert item["price_status"] == "estimate"
    assert item["revision"] == offer["revision"]
    assert item["available"] is True
    assert item["restrictions"] == offer.get("restrictions", [])
    # The provider's local time at the place is kept, not converted to UTC.
    assert item["starts_at"] == offer["startsAt"] == "2027-04-10T15:00:00+01:00"
    assert item["ends_at"] == offer["endsAt"]
    assert item["version"] == 1
    assert item["updated_by"]["display_name"] == "Bruno Silva"
    assert response.headers["etag"] == '"1"'
    assert _itinerary(bruno, trip)["items"] == [item]


def test_the_itinerary_is_there_when_the_trip_is_reopened_after_a_restart(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno = sign_in(BRUNO)
    items = [_added(bruno, trip, offer) for offer in (FLIGHT, HOTEL, TOUR)]

    # Another person, another API process: only the database connects the two.
    carla = sign_in(CARLA)

    assert _itinerary(carla, trip)["items"] == items


def test_adding_an_offer_twice_returns_the_item_that_is_already_there(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno, alice = sign_in(BRUNO), sign_in(ALICE)
    first = _added(bruno, trip, HOTEL)

    again = _add(alice, trip, HOTEL)

    assert again.status_code == 200
    assert again.json() == first
    assert _offers(alice, trip) == [HOTEL]


def test_the_same_offer_added_by_several_editors_at_once_becomes_one_item(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    editors = [sign_in(BRUNO if number % 2 else ALICE) for number in range(6)]
    start = threading.Barrier(len(editors))

    def add(client: TestClient) -> Response:
        start.wait()
        return _add(client, trip, HOTEL)

    with ThreadPoolExecutor(len(editors)) as pool:
        responses = list(pool.map(add, editors))

    assert sorted(response.status_code for response in responses) == [200] * 5 + [201]
    assert len({response.json()["id"] for response in responses}) == 1
    assert _offers(editors[0], trip) == [HOTEL]


def test_different_offers_added_at_once_never_conflict(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    offers = [FLIGHT, HOTEL, TOUR, FADO, HOTEL_REST]
    editors = [sign_in(BRUNO if number % 2 else ALICE) for number in range(len(offers))]
    start = threading.Barrier(len(offers))

    def add(pair: tuple[TestClient, str]) -> int:
        start.wait()
        return _add(pair[0], trip, pair[1]).status_code

    with ThreadPoolExecutor(len(offers)) as pool:
        statuses = list(pool.map(add, zip(editors, offers, strict=True)))

    assert statuses == [201] * len(offers)
    assert sorted(_offers(editors[0], trip)) == sorted(offers)


def test_an_offer_the_provider_does_not_know_is_not_added(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno = sign_in(BRUNO)

    response = _add(bruno, trip, "hotel-nowhere_20270410_20270413_p2")

    assert response.status_code == 422
    assert response.json()["code"] == "unknown_offer"
    assert _offers(bruno, trip) == []


def test_an_unavailable_offer_is_not_added(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    bruno = sign_in(BRUNO)
    provider_mock.control("PUT", f"/offers/{HOTEL}", {"available": False})

    response = _add(bruno, trip, HOTEL)

    assert response.status_code == 409
    assert response.json()["code"] == "offer_unavailable"
    assert "Alfama Riverside Hotel" in response.json()["detail"]
    assert _offers(bruno, trip) == []


# --- Provider failures ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fault", "reason", "retry_after"),
    [
        ({"mode": "unavailable"}, "error", "5"),
        ({"mode": "rate_limited", "retryAfterSeconds": 7}, "rate_limited", "7"),
        # Slower than the application's one-second provider timeout in these tests.
        ({"mode": "slow", "delayMs": 4000}, "timeout", "5"),
    ],
)
def test_a_failing_provider_is_reported_promptly_and_nothing_is_added(
    sign_in: SignIn,
    trip: dict[str, Any],
    provider_mock: ProviderMock,
    fault: dict[str, Any],
    reason: str,
    retry_after: str,
) -> None:
    bruno = sign_in(BRUNO)
    provider_mock.control("PUT", "/operations/getOffer/fault", fault)

    started = time.monotonic()
    response = _add(bruno, trip, HOTEL)
    elapsed = time.monotonic() - started

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["retry-after"] == retry_after
    problem = response.json()
    assert problem["code"] == "provider_unavailable"
    assert problem["reason"] == reason
    assert "nothing was added" in problem["detail"]
    assert elapsed < 3, "the request must not wait for the provider beyond its timeout"
    assert _offers(bruno, trip) == []

    # Once the provider recovers, the same request works.
    provider_mock.control("DELETE", "/faults")
    assert _add(bruno, trip, HOTEL).status_code == 201


def test_an_unreachable_provider_is_reported_and_reading_still_works(
    seeded_database_url: str, sign_in: SignIn, trip: dict[str, Any]
) -> None:
    existing = _added(sign_in(BRUNO), trip, HOTEL)
    # Nothing listens on port 1.
    offline = {"provider_base_url": "http://127.0.0.1:1/v1", "provider_token": "x"}
    with signed_in_clients(seeded_database_url, **offline) as open_client:
        bruno = open_client(BRUNO)

        response = _add(bruno, trip, TOUR)

        assert response.status_code == 503
        assert response.json()["reason"] == "unreachable"
        # What is already saved does not depend on the provider.
        assert _itinerary(bruno, trip)["items"] == [existing]


# --- Permissions ------------------------------------------------------------------------


def test_a_viewer_reads_the_itinerary_but_cannot_change_it(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno, carla = sign_in(BRUNO), sign_in(CARLA)
    hotel = _added(bruno, trip, HOTEL)
    before = _itinerary(carla, trip)["items"]

    refused = [
        _add(carla, trip, TOUR),
        _move(carla, trip, hotel, None),
        _remove(carla, trip, hotel),
        _refresh(carla, trip, hotel),
    ]

    assert [response.status_code for response in refused] == [403] * 4
    assert {response.json()["code"] for response in refused} == {"role_not_allowed"}
    assert {response.json()["required_role"] for response in refused} == {"editor"}
    assert _itinerary(carla, trip)["items"] == before == [hotel]


def test_a_nonparticipant_sees_and_changes_nothing(sign_in: SignIn, trip: dict[str, Any]) -> None:
    hotel = _added(sign_in(BRUNO), trip, HOTEL)
    diego = sign_in(DIEGO)

    responses = [
        diego.get(f"/api/trips/{trip['id']}/itinerary"),
        _add(diego, trip, TOUR),
        _move(diego, trip, hotel, None),
        _remove(diego, trip, hotel),
        _refresh(diego, trip, hotel),
    ]

    assert [response.status_code for response in responses] == [404] * 5
    assert {response.json()["code"] for response in responses} == {"trip_not_found"}
    assert _offers(sign_in(ALICE), trip) == [HOTEL]


def test_an_item_cannot_be_reached_through_another_trip(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    alice = sign_in(ALICE)
    hotel = _added(alice, trip, HOTEL)
    other = alice.post("/api/trips", json=TRIP).json()

    responses = [_move(alice, other, hotel, None), _remove(alice, other, hotel)]

    assert [response.status_code for response in responses] == [404, 404]
    assert {response.json()["code"] for response in responses} == {"item_not_found"}
    assert _offers(alice, trip) == [HOTEL]


# --- Arranging and removing, without losing changes -------------------------------------


def test_moving_an_item_changes_the_order_and_only_that_item(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno = sign_in(BRUNO)
    flight, hotel, tour = (_added(bruno, trip, offer) for offer in (FLIGHT, HOTEL, TOUR))
    assert _offers(bruno, trip) == [FLIGHT, HOTEL, TOUR]

    first = _move(bruno, trip, tour, None)
    assert first.status_code == 200
    assert first.headers["etag"] == '"2"'
    assert _offers(bruno, trip) == [TOUR, FLIGHT, HOTEL]

    assert _move(bruno, trip, flight, hotel).status_code == 200
    assert _offers(bruno, trip) == [TOUR, HOTEL, FLIGHT]

    assert _move(bruno, trip, first.json(), hotel).status_code == 200
    assert _offers(bruno, trip) == [HOTEL, TOUR, FLIGHT]

    versions = {item["offer_id"]: item["version"] for item in _itinerary(bruno, trip)["items"]}
    # The hotel was never moved, so nobody holding it gets a conflict.
    assert versions == {HOTEL: 1, TOUR: 3, FLIGHT: 2}
    assert bruno.get(f"/api/trips/{trip['id']}").json()["version"] == trip["version"]


def test_changing_an_item_requires_the_version_read(sign_in: SignIn, trip: dict[str, Any]) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)
    path = f"/api/trips/{trip['id']}/items/{hotel['id']}"

    responses = [bruno.patch(path, json={"after": None}), bruno.delete(path)]

    assert [response.status_code for response in responses] == [428, 428]
    assert {response.json()["code"] for response in responses} == {"precondition_required"}
    assert _itinerary(bruno, trip)["items"] == [hotel]


def test_a_stale_move_or_removal_is_refused_and_shows_the_current_item(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    alice, bruno = sign_in(ALICE), sign_in(BRUNO)
    flight = _added(bruno, trip, FLIGHT)
    hotel = _added(bruno, trip, HOTEL)
    moved = _move(alice, trip, hotel, None).json()

    # Bruno still holds version 1 of the hotel.
    responses = [_move(bruno, trip, hotel, flight), _remove(bruno, trip, hotel)]

    for response in responses:
        assert response.status_code == 412
        assert response.headers["etag"] == '"2"'
        problem = response.json()
        assert problem["code"] == "version_conflict"
        assert problem["current"] == moved
        assert "Alice Martin changed this item" in problem["detail"]
    assert _offers(bruno, trip) == [HOTEL, FLIGHT]
    # Resolving it: repeat the change on the version shown.
    assert _remove(bruno, trip, responses[1].json()["current"]).status_code == 204
    assert _offers(bruno, trip) == [FLIGHT]


@pytest.mark.parametrize("removals", [False, True], ids=["moves", "moves and removals"])
def test_of_many_simultaneous_changes_to_one_item_exactly_one_is_saved(
    sign_in: SignIn, trip: dict[str, Any], removals: bool
) -> None:
    setup = sign_in(BRUNO)
    flight, hotel, tour = (_added(setup, trip, offer) for offer in (FLIGHT, HOTEL, TOUR))
    editors = [sign_in(BRUNO if number % 2 else ALICE) for number in range(8)]
    start = threading.Barrier(len(editors))

    def change(numbered: tuple[int, TestClient]) -> Response:
        number, client = numbered
        start.wait()
        # Everyone saw version 1 of the tour.
        if removals and number % 2:
            return _remove(client, trip, tour)
        return _move(client, trip, tour, None if number % 4 else flight)

    with ThreadPoolExecutor(len(editors)) as pool:
        responses = list(pool.map(change, enumerate(editors)))

    statuses = [response.status_code for response in responses]
    saved = [response for response in responses if response.status_code in {200, 204}]
    assert len(saved) == 1, statuses
    # The others are told the item changed (412) or, after a removal, that it is gone (404).
    assert set(statuses) <= {200, 204, 404, 412}
    items = {item["offer_id"]: item for item in _itinerary(setup, trip)["items"]}
    if saved[0].status_code == 204:
        assert sorted(items) == sorted([FLIGHT, HOTEL])
    else:
        assert items[TOUR] == saved[0].json()
        assert items[TOUR]["version"] == 2
        refused = [response for response in responses if response.status_code == 412]
        assert all(response.json()["current"] == items[TOUR] for response in refused)
    assert items[HOTEL] == hotel
    assert items[FLIGHT] == flight


def test_an_item_someone_else_removed_is_explained(sign_in: SignIn, trip: dict[str, Any]) -> None:
    alice, bruno = sign_in(ALICE), sign_in(BRUNO)
    flight = _added(bruno, trip, FLIGHT)
    hotel = _added(bruno, trip, HOTEL)
    assert _remove(alice, trip, hotel).status_code == 204

    gone = [
        _move(bruno, trip, hotel, None),
        _remove(bruno, trip, hotel),
        _refresh(bruno, trip, hotel),
    ]
    anchored = _move(bruno, trip, flight, hotel)

    assert [response.status_code for response in gone] == [404] * 3
    assert {response.json()["code"] for response in gone} == {"item_not_found"}
    assert "someone may have removed it" in gone[0].json()["detail"]
    assert anchored.status_code == 422
    assert anchored.json()["code"] == "unknown_anchor"
    assert _itinerary(bruno, trip)["items"] == [flight]


def test_an_item_cannot_be_placed_after_itself(sign_in: SignIn, trip: dict[str, Any]) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)

    response = _move(bruno, trip, hotel, hotel)

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_move"
    assert (
        bruno.patch(
            f"/api/trips/{trip['id']}/items/{hotel['id']}", json={}, headers={"If-Match": '"1"'}
        ).status_code
        == 422
    )


# --- Warnings and costs -----------------------------------------------------------------


def test_an_empty_itinerary_says_what_is_missing_and_states_its_rules(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    itinerary = _itinerary(sign_in(CARLA), trip)

    assert [warning["code"] for warning in itinerary["warnings"]] == [
        "night_without_accommodation",
        "no_transport",
    ]
    assert itinerary["warnings"][0]["details"] == {"from": "2027-04-10", "to": "2027-04-16"}
    assert itinerary["costs"] == {
        "estimated_total": {"amount": "0.00", "currency": "USD"},
        "budget": {"amount": "2500.00", "currency": "USD"},
        "remaining": {"amount": "2500.00", "currency": "USD"},
        "over_budget_by": None,
    }
    assert any(
        "Travel time between places is not considered" in rule for rule in itinerary["rules"]
    )


def test_warnings_follow_the_items_as_the_plan_is_built(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno = sign_in(BRUNO)

    _added(bruno, trip, FLIGHT)
    _added(bruno, trip, HOTEL)
    itinerary = _itinerary(bruno, trip)
    assert [warning["code"] for warning in itinerary["warnings"]] == ["night_without_accommodation"]
    assert itinerary["warnings"][0]["details"] == {"from": "2027-04-13", "to": "2027-04-16"}

    _added(bruno, trip, HOTEL_REST)
    assert _codes(bruno, trip) == []

    tour = _added(bruno, trip, TOUR)
    sintra = _added(bruno, trip, SINTRA)
    _added(bruno, trip, FADO)
    overlapping = _added(bruno, trip, HOTEL_OVERLAPPING)
    itinerary = _itinerary(bruno, trip)
    overlaps = [w for w in itinerary["warnings"] if w["code"] == "schedule_overlap"]
    # The two daytime activities, and the extra hotel against each of the other two; the
    # evening show and the stays that contain the activities are not conflicts.
    pairs = {frozenset(w["item_ids"]) for w in overlaps}
    assert frozenset({tour["id"], sintra["id"]}) in pairs
    assert len(pairs) == 3
    assert all(overlapping["id"] in pair for pair in pairs if tour["id"] not in pair)


def test_costs_are_exact_sums_of_estimates_compared_with_the_budget(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    alice = sign_in(ALICE)
    for offer in (HOTEL, HOTEL_REST, TOUR):
        _added(alice, trip, offer)

    costs = _itinerary(alice, trip)["costs"]
    assert costs["estimated_total"] == {"amount": "848.00", "currency": "USD"}  # 420 + 358 + 70
    assert costs["remaining"] == {"amount": "1652.00", "currency": "USD"}

    lowered = alice.patch(
        f"/api/trips/{trip['id']}",
        json={"budget": {"amount": "800.50", "currency": "USD"}},
        headers={"If-Match": f'"{trip["version"]}"'},
    )
    assert lowered.status_code == 200
    itinerary = _itinerary(alice, trip)
    assert itinerary["costs"]["remaining"] is None
    assert itinerary["costs"]["over_budget_by"] == {"amount": "47.50", "currency": "USD"}
    assert "over_budget" in [warning["code"] for warning in itinerary["warnings"]]


def test_a_price_past_its_validity_is_flagged_until_it_is_refreshed(
    sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)
    assert "price_expired" not in _codes(bruno, trip)

    # Time passes: the quote's deadline is now behind us.
    run_sql(
        seeded_database_url, "UPDATE itinerary_items SET valid_until = now() - interval '1 minute'"
    )

    itinerary = _itinerary(bruno, trip)
    expired = [w for w in itinerary["warnings"] if w["code"] == "price_expired"]
    assert [w["item_ids"] for w in expired] == [[hotel["id"]]]
    assert itinerary["as_of"] > itinerary["items"][0]["valid_until"]

    refreshed = _refresh(bruno, trip, hotel)

    assert refreshed.status_code == 200
    assert refreshed.json()["changed"] == []
    assert refreshed.json()["item"]["version"] == 2
    assert "price_expired" not in _codes(bruno, trip)


# --- Refreshing terms -------------------------------------------------------------------


def test_refreshing_shows_a_changed_price_and_updates_the_total(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)
    provider_mock.control("PUT", f"/offers/{HOTEL}", {"price": "455.00"})
    # Until someone refreshes, the itinerary keeps the estimate it was given.
    assert _itinerary(bruno, trip)["items"][0]["price"]["amount"] == "420.00"

    response = _refresh(bruno, trip, hotel)

    assert response.status_code == 200
    body = response.json()
    assert body["changed"] == ["price"]
    assert body["item"]["price"] == {"amount": "455.00", "currency": "USD"}
    assert body["item"]["revision"] != hotel["revision"]
    assert body["item"]["quoted_at"] > hotel["quoted_at"]
    assert body["item"]["price_status"] == "estimate"
    assert response.headers["etag"] == '"2"'
    assert _itinerary(bruno, trip)["costs"]["estimated_total"]["amount"] == "455.00"
    # Whoever still holds the old version cannot act on the old terms unseen.
    assert _remove(bruno, trip, hotel).status_code == 412


def test_an_offer_that_became_unavailable_stays_visible_and_flagged(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)
    provider_mock.control("PUT", f"/offers/{HOTEL}", {"available": False})

    response = _refresh(bruno, trip, hotel)

    assert response.status_code == 200
    assert response.json()["changed"] == ["available"]
    assert response.json()["item"]["available"] is False
    itinerary = _itinerary(bruno, trip)
    unavailable = [w for w in itinerary["warnings"] if w["code"] == "offer_unavailable"]
    assert [w["item_ids"] for w in unavailable] == [[hotel["id"]]]
    assert "no longer available" in unavailable[0]["message"]


def test_a_refresh_the_provider_cannot_answer_leaves_the_item_as_it_was(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    bruno = sign_in(BRUNO)
    hotel = _added(bruno, trip, HOTEL)
    provider_mock.control("PUT", f"/offers/{HOTEL}", {"price": "455.00"})
    provider_mock.control("PUT", "/operations/getOffer/fault", {"mode": "unavailable"})

    response = _refresh(bruno, trip, hotel)

    assert response.status_code == 503
    assert "keeps the terms it had" in response.json()["detail"]
    assert _itinerary(bruno, trip)["items"] == [hotel]
