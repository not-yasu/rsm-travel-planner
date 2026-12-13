"""Search (US-03) against the provider mock as a separate process, with suppliers failing.

Faults are injected through the mock's control API; the application only ever uses the
provider's public contract.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import pytest
from httpx2 import Response
from starlette.testclient import TestClient

from tests.conftest import ProviderMock, SignIn, run_sql, signed_in_clients

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CARLA = "carla@example.test"
DIEGO = "diego@example.test"

# A week in Lisbon for two (provider-mock/README.md lists the fixtures).
TRIP: dict[str, Any] = {
    "name": "Lisbon week",
    "destinations": ["Lisbon", "Porto"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "travelers": 2,
    "budget": {"amount": "2500.00", "currency": "USD"},
}
STAYS = {"category": "accommodation"}
# Whole-week stays for two, cheapest first: supplier-b has Belem, supplier-a the others.
BELEM = "hotel-lis-belem_20270410_20270417_p2"
ALFAMA = "hotel-lis-alfama_20270410_20270417_p2"
BAIXA = "hotel-lis-baixa_20270410_20270417_p2"
DAY_11 = {"category": "activity", "starts_on": "2027-04-11", "ends_on": "2027-04-11"}
TOUR = "tour-lis-alfama_20270411_p2"  # 10:00 to 13:00, 70.00
FADO = "show-lis-fado_20270411_p2"  # 20:30 to 23:00, 130.00
SINTRA = "trip-lis-sintra_20270411_p2"  # 09:00 to 17:00, 158.00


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


def _search(client: TestClient, trip: dict[str, Any], body: dict[str, Any]) -> Response:
    return client.post(f"/api/trips/{trip['id']}/searches", json=body)


def _searched(client: TestClient, trip: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    response = _search(client, trip, body)
    assert response.status_code == 201, response.text
    search: dict[str, Any] = response.json()
    return search


def _ids(search: dict[str, Any]) -> list[str]:
    return [result["offer_id"] for result in search["results"]]


def _stored(database_url: str) -> int:
    count: int = run_sql(database_url, "SELECT count(*) FROM searches")[0][0]
    return count


def _age(database_url: str, search_id: str, seconds: int) -> None:
    run_sql(
        database_url,
        "UPDATE searches SET fetched_at = fetched_at - make_interval(secs => :seconds) "
        "WHERE id = :id",
        seconds=seconds,
        id=uuid.UUID(search_id),
    )


def _fail(provider_mock: ProviderMock, supplier: str, **fault: Any) -> None:
    provider_mock.control("PUT", f"/suppliers/{supplier}/fault", {"mode": "unavailable"} | fault)


# --- What a search shows ----------------------------------------------------------------


def test_a_search_shows_price_schedule_availability_and_restrictions_as_estimates(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    response = _search(sign_in(BRUNO), trip, STAYS)

    assert response.status_code == 201
    search = response.json()
    assert response.headers["Location"] == f"/api/searches/{search['id']}"
    assert search["outcome"] == "complete"
    assert search["message"] == "Every supplier answered: 3 options."
    assert search["suppliers_failed"] == []
    assert _ids(search) == [BELEM, ALFAMA, BAIXA]
    cheapest = search["results"][0]
    provider = provider_mock.offer(BELEM)
    assert cheapest["price"] == provider["price"] == {"amount": "626.50", "currency": "USD"}
    # Never presented as a confirmed or guaranteed price.
    assert {result["price_status"] for result in search["results"]} == {"estimate"}
    assert cheapest["starts_at"] == "2027-04-10T15:00:00+01:00"
    assert cheapest["ends_at"] == "2027-04-17T11:00:00+01:00"
    assert cheapest["available"] is True
    assert cheapest["restrictions"] == provider["restrictions"]
    assert cheapest["revision"] == provider["revision"]
    assert cheapest["title"] == provider["title"]
    assert cheapest["reasons"] == [
        "fits the remaining budget: 626.50 of 2500.00 USD",
        "no schedule conflict",
    ]


def test_what_is_not_given_comes_from_the_trip(sign_in: SignIn, trip: dict[str, Any]) -> None:
    alice = sign_in(ALICE)

    assert _searched(alice, trip, STAYS)["query"] == {
        "category": "accommodation",
        "destination": "Lisbon",
        "origin": None,
        "starts_on": "2027-04-10",
        "ends_on": "2027-04-17",
        "travelers": 2,
    }

    # The organizer changes the party size; searches follow it.
    changed = alice.patch(
        f"/api/trips/{trip['id']}", json={"travelers": 3}, headers={"If-Match": '"1"'}
    )
    assert changed.status_code == 200
    assert changed.json()["travelers"] == 3
    for_three = _searched(alice, trip, STAYS)
    assert for_three["query"]["travelers"] == 3
    # Alfama sleeps two, so it is not offered to three.
    assert _ids(for_three) == [
        "hotel-lis-belem_20270410_20270417_p3",
        "hotel-lis-baixa_20270410_20270417_p3",
    ]


def test_the_query_can_be_adjusted(sign_in: SignIn, trip: dict[str, Any]) -> None:
    flights = _searched(
        sign_in(CARLA),
        trip,
        {
            "category": "transport",
            "origin": "London",
            "starts_on": "2027-04-10",
            "ends_on": "2027-04-10",
            "travelers": 1,
        },
    )

    assert flights["query"]["origin"] == "London"
    assert [(result["origin"], result["destination"]) for result in flights["results"]] == [
        ("London", "Lisbon"),
        ("London", "Lisbon"),
    ]
    assert {result["travelers"] for result in flights["results"]} == {1}


def test_freshness_is_stated(
    sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    carla = sign_in(CARLA)
    search = _searched(carla, trip, STAYS)

    instants = [
        datetime.fromisoformat(search[field])
        for field in ("searched_at", "fetched_at", "as_of", "fresh_until")
    ]
    assert all(instant.tzinfo is not None for instant in instants)
    assert search["age_seconds"] == 0
    assert (instants[3] - instants[1]).total_seconds() == 60
    assert all(
        datetime.fromisoformat(result["valid_until"]).tzinfo is not None
        for result in search["results"]
    )

    _age(seeded_database_url, search["id"], 45)
    later = carla.get(f"/api/searches/{search['id']}").json()
    assert 45 <= later["age_seconds"] <= 50
    assert later["searched_at"] == search["searched_at"]


# --- The four outcomes ------------------------------------------------------------------


def test_no_matches_is_an_empty_search_not_a_failure(sign_in: SignIn, trip: dict[str, Any]) -> None:
    search = _searched(sign_in(CARLA), trip, STAYS | {"destination": "Atlantis"})

    assert search["outcome"] == "empty"
    assert search["results"] == []
    assert search["suppliers_failed"] == []
    assert search["message"] == "Every supplier answered and none has an option for this search."


def test_when_one_supplier_fails_the_others_results_stay_useful(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    _fail(provider_mock, "supplier-b")

    search = _searched(sign_in(CARLA), trip, STAYS)

    assert search["outcome"] == "partial"
    assert [failure["provider_id"] for failure in search["suppliers_failed"]] == ["supplier-b"]
    assert search["suppliers_failed"][0]["code"] == "PROVIDER_UNAVAILABLE"
    assert "supplier-b" in search["message"]
    # Supplier A's offers are still listed and ranked.
    assert _ids(search) == [ALFAMA, BAIXA]
    assert {result["provider_id"] for result in search["results"]} == {"supplier-a"}


def test_a_supplier_that_times_out_is_named(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    _fail(provider_mock, "supplier-a", mode="timeout", delayMs=50)

    search = _searched(sign_in(CARLA), trip, STAYS)

    assert search["outcome"] == "partial"
    assert [(f["provider_id"], f["code"]) for f in search["suppliers_failed"]] == [
        ("supplier-a", "PROVIDER_TIMEOUT")
    ]
    assert _ids(search) == [BELEM]


def test_partial_with_nothing_found_is_still_partial_not_empty(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    _fail(provider_mock, "supplier-b")

    search = _searched(sign_in(CARLA), trip, STAYS | {"destination": "Atlantis"})

    # Supplier B might have had something: this cannot be called an empty result.
    assert search["outcome"] == "partial"
    assert search["results"] == []


def test_when_no_supplier_answers_the_search_fails_and_nothing_is_stored(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    for supplier in ("supplier-a", "supplier-b"):
        _fail(provider_mock, supplier)
    carla = sign_in(CARLA)

    response = _search(carla, trip, STAYS)

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem["code"] == "provider_unavailable"
    assert "no options could be searched" in problem["detail"]
    assert int(response.headers["Retry-After"]) == problem["retry_after_seconds"] > 0
    assert _stored(seeded_database_url) == 0

    # A failure is not remembered: the next attempt reaches the provider again.
    provider_mock.control("DELETE", "/faults")
    assert _searched(carla, trip, STAYS)["outcome"] == "complete"


def test_a_rate_limited_provider_passes_on_when_to_retry(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    provider_mock.control(
        "PUT", "/operations/searchOffers/fault", {"mode": "rate_limited", "retryAfterSeconds": 7}
    )

    response = _search(sign_in(CARLA), trip, STAYS)

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "7"
    assert response.json()["reason"] == "rate_limited"


def test_a_provider_slower_than_the_timeout_does_not_keep_the_user_waiting(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    # The application's timeout is 1 second in these tests.
    provider_mock.control(
        "PUT", "/operations/searchOffers/fault", {"mode": "slow", "delayMs": 4000}
    )
    carla = sign_in(CARLA)

    started = time.monotonic()
    response = _search(carla, trip, STAYS)
    elapsed = time.monotonic() - started

    assert response.status_code == 503
    assert response.json()["reason"] == "timeout"
    assert elapsed < 3
    assert _stored(seeded_database_url) == 0


def test_an_unreachable_provider_is_a_failed_search(seeded_database_url: str) -> None:
    # Nothing listens on port 1.
    settings = {"provider_base_url": "http://127.0.0.1:1/v1", "provider_token": "x"}
    with signed_in_clients(seeded_database_url, **settings) as sign_in:
        alice = sign_in(ALICE)
        trip = alice.post("/api/trips", json=TRIP).json()

        response = _search(alice, trip, STAYS)

    assert response.status_code == 503
    assert response.json()["reason"] == "unreachable"


# --- Reuse of stored answers --------------------------------------------------------------


def test_the_same_query_within_a_minute_reuses_the_stored_answer(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    first = _searched(sign_in(BRUNO), trip, STAYS)
    # The provider changes its price; a stored answer does not follow it.
    provider_mock.control("PUT", f"/offers/{BELEM}", {"price": "700.00"})

    # Another participant, another API process, the destination in another case.
    response = _search(sign_in(CARLA), trip, STAYS | {"destination": "LISBON"})

    assert response.status_code == 200
    again = response.json()
    assert again["reused"] is True
    assert again["id"] == first["id"]
    assert again["fetched_at"] == first["fetched_at"]
    assert again["results"][0]["price"]["amount"] == "626.50"
    assert _stored(seeded_database_url) == 1


def test_after_the_freshness_window_the_provider_is_asked_again(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    carla = sign_in(CARLA)
    first = _searched(carla, trip, STAYS)
    provider_mock.control("PUT", f"/offers/{BELEM}", {"price": "700.00"})
    _age(seeded_database_url, first["id"], 61)

    second = _searched(carla, trip, STAYS)

    assert second["id"] != first["id"]
    assert second["reused"] is False
    prices = {result["offer_id"]: result["price"]["amount"] for result in second["results"]}
    assert prices[BELEM] == "700.00"
    # The earlier answer is still there, as it was shown.
    earlier = carla.get(f"/api/searches/{first['id']}").json()
    assert earlier["results"][0]["price"]["amount"] == "626.50"
    assert earlier["age_seconds"] >= 61


def test_a_different_query_or_trip_is_not_answered_from_another_search(
    sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    alice = sign_in(ALICE)
    first = _searched(alice, trip, STAYS)

    other_dates = _searched(alice, trip, STAYS | {"ends_on": "2027-04-13"})
    other_trip = alice.post("/api/trips", json=TRIP | {"name": "Another"}).json()
    same_query_elsewhere = _searched(alice, other_trip, STAYS)

    assert len({first["id"], other_dates["id"], same_query_elsewhere["id"]}) == 3
    assert same_query_elsewhere["trip_id"] == other_trip["id"]
    assert _stored(seeded_database_url) == 3


def test_a_partial_answer_is_not_reused_so_a_retry_can_be_complete(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    carla = sign_in(CARLA)
    _fail(provider_mock, "supplier-b")
    partial = _searched(carla, trip, STAYS)
    provider_mock.control("DELETE", "/faults")

    retry = _searched(carla, trip, STAYS)

    assert (partial["outcome"], retry["outcome"]) == ("partial", "complete")
    assert retry["id"] != partial["id"]
    assert _ids(retry) == [BELEM, ALFAMA, BAIXA]


def test_identical_searches_arriving_together_share_one_provider_call(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    # Slow enough for every request to arrive while the first is still waiting.
    provider_mock.control("PUT", "/operations/searchOffers/fault", {"mode": "slow", "delayMs": 400})
    # One API process, as browsers hitting the same replica.
    carla = sign_in(CARLA)
    start = threading.Barrier(6)

    def search(_: int) -> Response:
        start.wait()
        return _search(carla, trip, STAYS)

    with ThreadPoolExecutor(6) as pool:
        responses = list(pool.map(search, range(6)))

    assert sorted(response.status_code for response in responses) == [200] * 5 + [201]
    assert len({response.json()["id"] for response in responses}) == 1
    assert [response.json()["reused"] for response in responses].count(False) == 1
    assert all(_ids(response.json()) == [BELEM, ALFAMA, BAIXA] for response in responses)
    assert _stored(seeded_database_url) == 1


def test_searches_waiting_on_the_same_call_all_learn_that_it_failed(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock, seeded_database_url: str
) -> None:
    provider_mock.control(
        "PUT", "/operations/searchOffers/fault", {"mode": "slow", "delayMs": 4000}
    )
    carla = sign_in(CARLA)
    start = threading.Barrier(4)

    def search(_: int) -> Response:
        start.wait()
        return _search(carla, trip, STAYS)

    started = time.monotonic()
    with ThreadPoolExecutor(4) as pool:
        responses = list(pool.map(search, range(4)))

    assert [response.status_code for response in responses] == [503] * 4
    assert time.monotonic() - started < 3
    assert _stored(seeded_database_url) == 0
    # Nothing is left in flight: the next search starts a new call.
    provider_mock.control("DELETE", "/faults")
    assert _searched(carla, trip, STAYS)["outcome"] == "complete"


def test_answers_older_than_a_day_are_deleted(
    sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    carla = sign_in(CARLA)
    old = _searched(carla, trip, STAYS)
    recent = _searched(carla, trip, DAY_11)
    _age(seeded_database_url, old["id"], 24 * 3600 + 1)
    _age(seeded_database_url, recent["id"], 23 * 3600)

    _searched(carla, trip, STAYS)

    gone = carla.get(f"/api/searches/{old['id']}")
    assert gone.status_code == 404
    assert gone.json()["code"] == "search_not_found"
    assert carla.get(f"/api/searches/{recent['id']}").status_code == 200


# --- Fit with the trip --------------------------------------------------------------------


def test_results_are_ranked_against_the_itinerary_and_say_why(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    bruno = sign_in(BRUNO)
    before = _searched(bruno, trip, DAY_11)
    assert _ids(before) == [TOUR, FADO, SINTRA]

    added = bruno.post(f"/api/trips/{trip['id']}/items", json={"offer_id": SINTRA})
    assert added.status_code == 201
    sintra = added.json()

    # The same stored answer, read again: ranked against the itinerary as it is now.
    after = bruno.get(f"/api/searches/{before['id']}").json()

    assert after["fetched_at"] == before["fetched_at"]
    assert _ids(after) == [FADO, TOUR, SINTRA]
    fado, tour, chosen = after["results"]
    assert fado["reasons"] == [
        "fits the remaining budget: 130.00 of 2342.00 USD",
        "no schedule conflict",
    ]
    assert tour["conflicts_with"] == [sintra["id"]]
    assert tour["reasons"][1] == f"overlaps with {sintra['title']}"
    assert chosen["in_itinerary"] is True
    assert chosen["reasons"][0] == "already in the itinerary"
    assert after["remaining_budget"] == {"amount": "2342.00", "currency": "USD"}


def test_options_over_the_remaining_budget_are_listed_after_those_that_fit(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    alice = sign_in(ALICE)
    changed = alice.patch(
        f"/api/trips/{trip['id']}",
        json={"budget": {"amount": "100.00", "currency": "USD"}},
        headers={"If-Match": '"1"'},
    )
    assert changed.status_code == 200

    search = _searched(alice, trip, DAY_11)

    assert [(r["offer_id"], r["fits_budget"]) for r in search["results"]] == [
        (TOUR, True),
        (FADO, False),
        (SINTRA, False),
    ]
    assert search["results"][1]["reasons"][0] == (
        "over the remaining budget of 100.00 USD by 30.00 USD"
    )


def test_offers_the_provider_marks_unavailable_are_counted_not_listed(
    sign_in: SignIn, trip: dict[str, Any], provider_mock: ProviderMock
) -> None:
    provider_mock.control("PUT", f"/offers/{BELEM}", {"available": False})

    search = _searched(sign_in(CARLA), trip, STAYS)

    assert _ids(search) == [ALFAMA, BAIXA]
    assert search["unavailable_count"] == 1
    assert search["message"] == (
        "Every supplier answered: 2 options. 1 more are no longer available."
    )


# --- Permissions and input ----------------------------------------------------------------


def test_searches_belong_to_the_trip_and_only_its_participants_see_them(
    sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    search = _searched(sign_in(CARLA), trip, STAYS)
    outsider = sign_in(DIEGO)

    refused = _search(outsider, trip, STAYS)
    assert refused.status_code == 404
    assert refused.json()["code"] == "trip_not_found"

    by_id = outsider.get(f"/api/searches/{search['id']}")
    assert by_id.status_code == 404
    assert by_id.json()["code"] == "search_not_found"
    # Indistinguishable from a search that does not exist.
    unknown = outsider.get(f"/api/searches/{uuid.uuid4()}")
    assert unknown.json()["detail"] == by_id.json()["detail"]

    # Every participant, viewers included, reads it.
    assert sign_in(BRUNO).get(f"/api/searches/{search['id']}").json()["id"] == search["id"]
    assert _stored(seeded_database_url) == 1


def test_someone_removed_from_the_trip_no_longer_reads_its_searches(
    sign_in: SignIn, trip: dict[str, Any]
) -> None:
    alice, carla = sign_in(ALICE), sign_in(CARLA)
    search = _searched(carla, trip, STAYS)
    carla_id = carla.get("/api/me").json()["id"]

    assert alice.delete(f"/api/trips/{trip['id']}/members/{carla_id}").status_code == 204

    assert carla.get(f"/api/searches/{search['id']}").status_code == 404
    assert _search(carla, trip, STAYS).status_code == 404


def test_searching_requires_a_session(client: TestClient) -> None:
    anonymous = client.post(
        f"/api/trips/{uuid.uuid4()}/searches", json=STAYS, headers={"X-Requested-With": "test"}
    )

    assert anonymous.status_code == 401
    assert client.get(f"/api/searches/{uuid.uuid4()}").status_code == 401


@pytest.mark.parametrize(
    ("body", "code"),
    [
        pytest.param({"category": "transport"}, "origin_required", id="transport without origin"),
        pytest.param(
            STAYS | {"starts_on": "2027-04-14", "ends_on": "2027-04-12"},
            "dates_out_of_order",
            id="ends before it starts",
        ),
        pytest.param(
            STAYS | {"ends_on": "2027-06-30"}, "search_rejected", id="refused by the provider"
        ),
        pytest.param({"category": "cruise"}, None, id="unknown category"),
        pytest.param({}, None, id="no category"),
        pytest.param(STAYS | {"travelers": 0}, None, id="no travelers"),
        pytest.param(STAYS | {"travelers": 21}, None, id="too many travelers"),
        pytest.param(STAYS | {"destination": "  "}, None, id="blank destination"),
        pytest.param(STAYS | {"sort": "price"}, None, id="unknown field"),
    ],
)
def test_an_invalid_search_is_explained_and_nothing_is_stored(
    sign_in: SignIn,
    trip: dict[str, Any],
    seeded_database_url: str,
    body: dict[str, Any],
    code: str | None,
) -> None:
    response = _search(sign_in(CARLA), trip, body)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    problem = response.json()
    assert problem.get("code") == code
    assert problem["detail"]
    assert _stored(seeded_database_url) == 0
