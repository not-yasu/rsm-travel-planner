"""Bookings (US-07, US-08) against the provider mock as a separate process.

The worker runs as it would in its own process, with its own database pool and provider
client. Lost responses, outages and pending outcomes are injected through the mock's
control API; the application only ever uses the provider's public contract.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

import httpx2
import pytest
from httpx2 import Response
from starlette.testclient import TestClient

from tests.conftest import (
    PROVIDER_TOKEN,
    ProviderMock,
    SignIn,
    make_jobs_due,
    run_sql,
    signed_in_clients,
    work,
)

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CARLA = "carla@example.test"
DIEGO = "diego@example.test"

TRIP: dict[str, Any] = {
    "name": "Lisbon week",
    "destinations": ["Lisbon"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "travelers": 2,
    "budget": {"amount": "2500.00", "currency": "USD"},
}
TOUR = "tour-lis-alfama_20270411_p2"  # 70.00
FADO = "show-lis-fado_20270411_p2"  # 130.00
SINTRA = "trip-lis-sintra_20270411_p2"
HOTEL = "hotel-lis-alfama_20270410_20270413_p2"


class Work(Protocol):
    def __call__(self, *, now: bool = False) -> int:
        """Run every due job and return how many ran; ``now`` skips the wait for retries."""
        ...


@pytest.fixture
def sign_in(seeded_database_url: str, provider_mock: ProviderMock) -> Iterator[SignIn]:
    with signed_in_clients(seeded_database_url, **provider_mock.settings) as open_client:
        yield open_client


@pytest.fixture
def run_worker(seeded_database_url: str, provider_mock: ProviderMock) -> Work:
    """A worker process catching up with its queue."""

    def run(*, now: bool = False) -> int:
        if now:
            make_jobs_due(seeded_database_url)
        return work(seeded_database_url, **provider_mock.settings)

    return run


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


@pytest.fixture
def bruno(sign_in: SignIn) -> TestClient:
    return sign_in(BRUNO)


@pytest.fixture
def tour(bruno: TestClient, trip: dict[str, Any]) -> dict[str, Any]:
    return _added(bruno, trip, TOUR)


def _added(client: TestClient, trip: dict[str, Any], offer_id: str) -> dict[str, Any]:
    response = client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": offer_id})
    assert response.status_code == 201, response.text
    item: dict[str, Any] = response.json()
    return item


def _book(client: TestClient, trip: dict[str, Any], item: dict[str, Any], **terms: Any) -> Response:
    """Ask to book the item at the terms on screen (the item's, unless told otherwise)."""
    body = {"revision": item["revision"], "price": item["price"]} | terms
    return client.post(f"/api/trips/{trip['id']}/items/{item['id']}/bookings", json=body)


def _requested(client: TestClient, trip: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    response = _book(client, trip, item)
    assert response.status_code == 202, response.text
    booking: dict[str, Any] = response.json()
    return booking


def _booking(client: TestClient, booking: dict[str, Any]) -> dict[str, Any]:
    response = client.get(f"/api/trips/{booking['trip_id']}/bookings/{booking['id']}")
    assert response.status_code == 200, response.text
    current: dict[str, Any] = response.json()
    return current


def _bookings(client: TestClient, trip: dict[str, Any]) -> list[dict[str, Any]]:
    response = client.get(f"/api/trips/{trip['id']}/bookings")
    assert response.status_code == 200, response.text
    bookings: list[dict[str, Any]] = response.json()
    return bookings


def _item(client: TestClient, trip: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    items = client.get(f"/api/trips/{trip['id']}/itinerary").json()["items"]
    return next(candidate for candidate in items if candidate["id"] == item["id"])


def _statuses(booking: dict[str, Any]) -> list[str]:
    return [event["to_status"] for event in booking["history"]]


def _at_provider(provider_mock: ProviderMock) -> dict[str, int]:
    """How many bookings the provider itself has, by status."""
    counts: dict[str, int] = provider_mock.control("GET", "/state")["bookings"]
    return counts


def _fault(provider_mock: ProviderMock, operation: str, **fault: Any) -> None:
    provider_mock.control("PUT", f"/operations/{operation}/fault", fault)


def _price(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "USD"}


# --- US-07: current terms, explicit action ----------------------------------------------


def test_a_booking_is_requested_explicitly_and_confirmed_by_the_provider(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    response = _book(bruno, trip, tour)

    assert response.status_code == 202
    booking = response.json()
    assert response.headers["Location"] == f"/api/trips/{trip['id']}/bookings/{booking['id']}"
    # Requested is not booked, and its price is not a confirmed price.
    assert (booking["status"], booking["booked"]) == ("requested", False)
    assert booking["price_status"] == "not_confirmed"
    assert booking["accepted"]["price"] == tour["price"] == _price("70.00")
    assert booking["accepted"]["revision"] == tour["revision"]
    assert booking["requested_by"]["display_name"].startswith("Bruno")
    # The request itself sends nothing to the provider.
    assert _at_provider(provider_mock) == {}

    assert run_worker() == 1

    confirmed = _booking(bruno, booking)
    assert (confirmed["status"], confirmed["booked"]) == ("confirmed", True)
    assert confirmed["price_status"] == "confirmed"
    assert confirmed["provider_booking_id"]
    assert confirmed["resolved_at"] is not None
    assert confirmed["next_steps"] == []
    assert _statuses(confirmed) == ["requested", "submitting", "confirmed"]
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_terms_that_changed_since_the_user_saw_them_must_be_reviewed_first(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "95.00"})

    refused = _book(bruno, trip, tour)

    assert refused.status_code == 409
    problem = refused.json()
    assert problem["code"] == "terms_changed"
    assert "95.00 USD" in problem["detail"]
    assert problem["current"]["price"] == _price("95.00")
    assert problem["current"]["revision"] != tour["revision"]
    # Nothing was recorded or sent.
    assert _bookings(bruno, trip) == []
    assert run_worker() == 0
    assert _at_provider(provider_mock) == {}

    # Accepting the new terms is a new, explicit request with those terms.
    current = problem["current"]
    accepted = _book(bruno, trip, tour, revision=current["revision"], price=current["price"])
    assert accepted.status_code == 202
    run_worker()
    confirmed = _booking(bruno, accepted.json())
    assert confirmed["status"] == "confirmed"
    assert confirmed["accepted"]["price"] == _price("95.00")


@pytest.mark.parametrize(
    "terms",
    [
        pytest.param({"price": {"amount": "69.99", "currency": "USD"}}, id="another price"),
        pytest.param({"revision": "a-revision-from-yesterday"}, id="another revision"),
    ],
)
def test_a_request_with_terms_the_provider_does_not_have_now_is_refused(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any], terms: dict[str, Any]
) -> None:
    refused = _book(bruno, trip, tour, **terms)

    assert refused.status_code == 409
    assert refused.json()["code"] == "terms_changed"
    assert refused.json()["current"]["price"] == _price("70.00")
    assert _bookings(bruno, trip) == []


def test_an_unavailable_option_cannot_be_requested(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any], provider_mock: ProviderMock
) -> None:
    provider_mock.control("PUT", f"/offers/{TOUR}", {"available": False})

    refused = _book(bruno, trip, tour)

    assert refused.status_code == 409
    assert refused.json()["code"] == "offer_unavailable"
    assert _bookings(bruno, trip) == []


def test_when_the_terms_cannot_be_checked_nothing_is_requested(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any], provider_mock: ProviderMock
) -> None:
    _fault(provider_mock, "getOffer", mode="unavailable")

    refused = _book(bruno, trip, tour)

    assert refused.status_code == 503
    assert refused.json()["code"] == "provider_unavailable"
    assert "nothing was requested" in refused.json()["detail"]
    assert _bookings(bruno, trip) == []


def test_a_price_that_changes_before_the_provider_accepts_needs_a_new_confirmation(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    booking = _requested(bruno, trip, tour)
    # Between the user's click and the worker's call.
    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "95.00"})

    run_worker()

    stopped = _booking(bruno, booking)
    assert (stopped["status"], stopped["booked"]) == ("needs_confirmation", False)
    assert stopped["failure"]["code"] == "OFFER_CHANGED"
    assert "Nothing is booked" in stopped["explanation"]
    assert _at_provider(provider_mock) == {}
    # The old price was never booked, and it is not retried on its own.
    assert run_worker() == 0

    # The item is free again: its terms can be refreshed and accepted.
    refreshed = bruno.post(f"/api/trips/{trip['id']}/items/{tour['id']}/quote")
    assert refreshed.status_code == 200
    assert refreshed.json()["changed"] == ["price"]
    second = _requested(bruno, trip, refreshed.json()["item"])
    run_worker()

    confirmed = _booking(bruno, second)
    assert (confirmed["attempt"], confirmed["status"]) == (2, "confirmed")
    assert confirmed["client_reference"] != booking["client_reference"]
    assert confirmed["accepted"]["price"] == _price("95.00")
    assert _at_provider(provider_mock) == {"confirmed": 1}
    # The first attempt keeps its own outcome.
    assert [b["status"] for b in _bookings(bruno, trip)] == ["needs_confirmation", "confirmed"]


def test_an_option_that_becomes_unavailable_is_never_shown_as_booked(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    booking = _requested(bruno, trip, tour)
    provider_mock.control("PUT", f"/offers/{TOUR}", {"available": False})

    run_worker()

    rejected = _booking(bruno, booking)
    assert (rejected["status"], rejected["booked"]) == ("rejected", False)
    assert rejected["failure"]["code"] == "OFFER_UNAVAILABLE"
    assert rejected["next_steps"] == ["Choose another option."]
    assert _at_provider(provider_mock) == {}


def test_a_confirmed_price_does_not_follow_later_provider_prices(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    booking = _requested(bruno, trip, tour)
    run_worker()

    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "500.00"})

    confirmed = _booking(bruno, booking)
    assert confirmed["accepted"]["price"] == _price("70.00")
    assert confirmed["price_status"] == "confirmed"


# --- US-08: duplicates ------------------------------------------------------------------


def test_repeating_the_request_returns_the_same_booking(
    bruno: TestClient,
    sign_in: SignIn,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    first = _requested(bruno, trip, tour)

    # A second click, and the organizer asking for the same from another API process.
    again = _book(bruno, trip, tour)
    other = _book(sign_in(ALICE), trip, tour)

    assert (again.status_code, other.status_code) == (200, 200)
    assert again.json()["id"] == other.json()["id"] == first["id"]
    run_worker()
    # Once confirmed it is still the one booking of that item.
    after = _book(bruno, trip, tour)
    assert after.status_code == 200
    assert after.json()["status"] == "confirmed"
    assert len(_bookings(bruno, trip)) == 1
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_simultaneous_requests_for_one_item_create_one_booking(
    sign_in: SignIn,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    editors = [sign_in(BRUNO if number % 2 else ALICE) for number in range(6)]
    start = threading.Barrier(len(editors))

    def book(client: TestClient) -> Response:
        start.wait()
        return _book(client, trip, tour)

    with ThreadPoolExecutor(len(editors)) as pool:
        responses = list(pool.map(book, editors))

    assert sorted(response.status_code for response in responses) == [200] * 5 + [202]
    assert len({response.json()["id"] for response in responses}) == 1
    assert run_sql(seeded_database_url, "SELECT count(*) FROM bookings")[0][0] == 1
    assert run_sql(seeded_database_url, "SELECT count(*) FROM jobs")[0][0] == 1
    run_worker()
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_workers_handling_the_same_booking_at_once_book_it_once(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    booking = _requested(bruno, trip, tour)
    # Several jobs for the one booking, as after a lease expired on a worker still running.
    run_sql(
        seeded_database_url,
        "INSERT INTO jobs (id, kind, payload) SELECT gen_random_uuid(), kind, payload "
        "FROM jobs, generate_series(1, 3)",
    )
    start = threading.Barrier(4)

    def worker(_: int) -> int:
        start.wait()
        return work(seeded_database_url, **provider_mock.settings)

    with ThreadPoolExecutor(4) as pool:
        ran = sum(pool.map(worker, range(4)))

    assert ran == 4
    assert _booking(bruno, booking)["status"] == "confirmed"
    assert _at_provider(provider_mock) == {"confirmed": 1}


# --- US-08: lost responses, outages, pending outcomes -------------------------------------


def test_a_lost_response_is_unknown_not_failed_and_is_reconciled_without_a_second_booking(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    # The provider commits the booking and then holds the response past our timeout.
    _fault(provider_mock, "createBooking", mode="hang_after_commit", delayMs=3000, times=1)
    booking = _requested(bruno, trip, tour)

    run_worker()

    unknown = _booking(bruno, booking)
    assert (unknown["status"], unknown["booked"]) == ("unknown", False)
    assert unknown["price_status"] == "not_confirmed"
    assert "may or may not be booked" in unknown["explanation"]
    assert "not a failure" in unknown["explanation"]
    assert unknown["resolved_at"] is None
    # It exists at the provider; we just do not know it yet.
    assert _at_provider(provider_mock) == {"confirmed": 1}
    # Not due yet: it waits for its retry time.
    assert run_worker() == 0

    run_worker(now=True)
    reconciled = _booking(bruno, booking)
    assert (reconciled["status"], reconciled["booked"]) == ("confirmed", True)
    assert _statuses(reconciled) == ["requested", "submitting", "unknown", "confirmed"]
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_an_outage_leaves_the_booking_unknown_until_the_provider_answers(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    _fault(provider_mock, "createBooking", mode="unavailable")
    _fault(provider_mock, "getBookingByReference", mode="unavailable")
    booking = _requested(bruno, trip, tour)

    run_worker()
    for _ in range(3):
        run_worker(now=True)

    # However long the outage lasts, uncertainty never becomes success or failure.
    during = _booking(bruno, booking)
    assert (during["status"], during["booked"], during["needs_review"]) == ("unknown", False, False)
    assert _statuses(during) == ["requested", "submitting", "unknown"]
    assert _at_provider(provider_mock) == {}

    provider_mock.control("DELETE", "/faults")
    run_worker(now=True)

    assert _booking(bruno, booking)["status"] == "confirmed"
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_every_retry_reaches_the_provider_under_the_one_key_stored_with_the_intent(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    # The first two sends get no usable answer; the third is accepted.
    _fault(provider_mock, "createBooking", mode="unavailable", times=2)
    booking = _requested(bruno, trip, tour)
    key_at_request = run_sql(seeded_database_url, "SELECT idempotency_key FROM bookings")[0][0]
    run_worker()
    run_worker(now=True)
    run_worker(now=True)
    confirmed = _booking(bruno, booking)
    assert confirmed["status"] == "confirmed"

    # Asked through its public contract, the provider knows the booking by exactly the
    # key and reference recorded before anything was sent: the same request is a replay.
    replay = httpx2.post(
        f"{provider_mock.url}/v1/bookings",
        headers={"Authorization": f"Bearer {PROVIDER_TOKEN}", "Idempotency-Key": key_at_request},
        json={
            "clientReference": confirmed["client_reference"],
            "offerId": TOUR,
            "expectedOfferRevision": confirmed["accepted"]["revision"],
            "expectedPrice": confirmed["accepted"]["price"],
        },
        timeout=10,
    )

    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == confirmed["provider_booking_id"]
    assert confirmed["client_reference"] == f"trip-{trip['id']}-item-{tour['id']}-attempt-1"
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_retries_back_off_and_a_rate_limit_is_honoured(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    def wait_seconds() -> float:
        seconds: float = run_sql(
            seeded_database_url, "SELECT extract(epoch FROM run_at - now()) FROM jobs"
        )[0][0]
        return float(seconds)

    _fault(provider_mock, "createBooking", mode="rate_limited", retryAfterSeconds=40, times=1)
    booking = _requested(bruno, trip, tour)

    run_worker()

    # A 429 says nothing was created and nothing about the outcome: the status is kept.
    assert _booking(bruno, booking)["status"] == "submitting"
    assert 35 < wait_seconds() <= 40

    _fault(provider_mock, "createBooking", mode="unavailable")
    _fault(provider_mock, "getBookingByReference", mode="unavailable")
    waits = []
    for _ in range(4):
        run_worker(now=True)
        waits.append(round(wait_seconds()))
    # 5 seconds, doubling.
    assert waits == [5, 10, 20, 40]


def test_a_pending_booking_is_followed_until_the_provider_decides(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control("PUT", "/booking-outcome", {"status": "pending", "times": 1})
    booking = _requested(bruno, trip, tour)

    run_worker()
    run_worker(now=True)

    pending = _booking(bruno, booking)
    assert (pending["status"], pending["booked"]) == ("pending", False)
    assert "not booked yet" in pending["explanation"]
    assert pending["provider_booking_id"]

    provider_mock.control(
        "POST", f"/bookings/{pending['provider_booking_id']}/resolve", {"status": "confirmed"}
    )
    run_worker(now=True)

    confirmed = _booking(bruno, booking)
    assert confirmed["status"] == "confirmed"
    assert _statuses(confirmed) == ["requested", "submitting", "pending", "confirmed"]
    # Nothing left to do for it.
    assert run_worker(now=True) == 0


def test_a_pending_booking_that_fails_is_failed_with_the_reason_and_can_be_requested_again(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control(
        "PUT", "/booking-outcome", {"status": "pending", "resolvesTo": "failed", "times": 1}
    )
    booking = _requested(bruno, trip, tour)
    run_worker()
    pending = _booking(bruno, booking)
    provider_mock.control(
        "POST", f"/bookings/{pending['provider_booking_id']}/resolve", {"status": "failed"}
    )

    run_worker(now=True)

    failed = _booking(bruno, booking)
    assert (failed["status"], failed["booked"]) == ("failed", False)
    assert failed["failure"] == {
        "code": "SUPPLIER_DECLINED",
        "message": "The supplier declined the booking request.",
    }
    # A failed booking is never retried with its key; trying again is a person's choice.
    assert run_worker(now=True) == 0
    assert _booking(bruno, booking)["status"] == "failed"

    again = _requested(bruno, trip, _item(bruno, trip, tour))
    run_worker()
    assert (again["attempt"], _booking(bruno, again)["status"]) == (2, "confirmed")
    assert _at_provider(provider_mock) == {"confirmed": 1, "failed": 1}


def test_checking_now_brings_the_next_retry_forward(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    _fault(provider_mock, "createBooking", mode="hang_after_commit", delayMs=3000, times=1)
    booking = _requested(bruno, trip, tour)
    run_worker()
    assert run_worker() == 0

    checked = bruno.post(f"/api/trips/{trip['id']}/bookings/{booking['id']}/check")

    assert checked.status_code == 202
    assert checked.json()["status"] == "unknown"
    assert run_worker() == 1
    assert _booking(bruno, booking)["status"] == "confirmed"
    # Checking a booking with a final outcome changes nothing.
    assert bruno.post(f"/api/trips/{trip['id']}/bookings/{booking['id']}/check").status_code == 202
    assert run_worker() == 0
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_beyond_the_providers_key_retention_the_request_is_never_sent_again(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    _fault(provider_mock, "createBooking", mode="unavailable")
    _fault(provider_mock, "getBookingByReference", mode="unavailable")
    booking = _requested(bruno, trip, tour)
    run_worker()
    provider_mock.control("DELETE", "/faults")
    # Eight days later: the provider may have forgotten the idempotency key.
    run_sql(seeded_database_url, "UPDATE bookings SET created_at = now() - interval '8 days'")

    run_worker(now=True)

    stuck = _booking(bruno, booking)
    # Still unknown: giving up proves nothing. It is flagged for a person instead.
    assert (stuck["status"], stuck["booked"], stuck["needs_review"]) == ("unknown", False, True)
    assert stuck["client_reference"] in stuck["next_steps"][0]
    # No request was sent that could create a booking under a forgotten key.
    assert _at_provider(provider_mock) == {}
    assert run_worker(now=True) == 0


def test_beyond_the_retention_a_booking_the_provider_has_is_still_found_by_reference(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    _fault(provider_mock, "createBooking", mode="hang_after_commit", delayMs=3000, times=1)
    booking = _requested(bruno, trip, tour)
    run_worker()
    run_sql(seeded_database_url, "UPDATE bookings SET created_at = now() - interval '8 days'")

    run_worker(now=True)

    assert _booking(bruno, booking)["status"] == "confirmed"
    assert _at_provider(provider_mock) == {"confirmed": 1}


def test_a_worker_killed_mid_booking_is_resumed_by_another_without_a_duplicate(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
    seeded_database_url: str,
) -> None:
    # The provider commits the booking and keeps the worker waiting for the response.
    _fault(provider_mock, "createBooking", mode="hang_after_commit", delayMs=8000, times=1)
    booking = _requested(bruno, trip, tour)
    environment = {
        **os.environ,
        "DATABASE_URL": seeded_database_url,
        "PROVIDER_BASE_URL": f"{provider_mock.url}/v1",
        "PROVIDER_TOKEN": PROVIDER_TOKEN,
        "PROVIDER_TIMEOUT_SECONDS": "30",
        "WORKER_POLL_SECONDS": "0.1",
    }
    # The travel-planner-worker entry point, as a real process.
    process = subprocess.Popen(
        [sys.executable, "-c", "from travel_planner.app import worker; worker()"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 30
        while _at_provider(provider_mock) != {"confirmed": 1}:
            assert process.poll() is None, "the worker exited before sending the booking"
            assert time.monotonic() < deadline, "the worker did not send the booking in time"
            time.sleep(0.1)
    finally:
        # Killed without a chance to clean up, while waiting for the provider's response.
        process.kill()
        process.wait(timeout=10)

    # What the dead worker left behind: a request that may have been sent.
    interrupted = _booking(bruno, booking)
    assert (interrupted["status"], interrupted["booked"]) == ("submitting", False)
    assert run_sql(seeded_database_url, "SELECT status FROM jobs")[0][0] == "running"
    # Its lease protects the job for a while; nobody else takes it yet.
    assert run_worker() == 0

    run_sql(seeded_database_url, "UPDATE jobs SET lease_until = now() - interval '1 second'")
    assert run_worker() == 1

    resumed = _booking(bruno, booking)
    assert (resumed["status"], resumed["booked"]) == ("confirmed", True)
    assert _at_provider(provider_mock) == {"confirmed": 1}


# --- US-08: several bookings, each with its own outcome -----------------------------------


def test_one_booking_confirmed_and_another_failed_both_stay_visible_with_next_steps(
    bruno: TestClient,
    sign_in: SignIn,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    fado = _added(bruno, trip, FADO)
    _requested(bruno, trip, tour)
    run_worker()
    provider_mock.control("PUT", "/booking-outcome", {"status": "failed", "times": 1})
    _requested(bruno, trip, fado)
    run_worker()

    # A viewer sees each outcome on its own.
    first, second = _bookings(sign_in(CARLA), trip)

    assert (first["item_id"], first["status"], first["booked"]) == (tour["id"], "confirmed", True)
    assert (second["item_id"], second["status"], second["booked"]) == (fado["id"], "failed", False)
    assert second["next_steps"] == ["Request the booking again, or choose another option."]
    assert "Nothing is booked" in second["explanation"]
    assert _at_provider(provider_mock) == {"confirmed": 1, "failed": 1}

    # The failure does not undo the confirmed booking, and it can be tried again.
    again = _requested(bruno, trip, _item(bruno, trip, fado))
    run_worker()
    assert [b["status"] for b in _bookings(bruno, trip)] == ["confirmed", "failed", "confirmed"]
    assert _booking(bruno, again)["attempt"] == 2


# --- The itinerary item of a booking ------------------------------------------------------


def test_an_item_with_a_booking_in_progress_or_confirmed_cannot_be_removed_or_requoted(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any], run_worker: Work
) -> None:
    fado = _added(bruno, trip, FADO)
    booking = _requested(bruno, trip, tour)

    def remove() -> Response:
        return bruno.delete(
            f"/api/trips/{trip['id']}/items/{tour['id']}",
            headers={"If-Match": f'"{tour["version"]}"'},
        )

    def requote() -> Response:
        return bruno.post(f"/api/trips/{trip['id']}/items/{tour['id']}/quote")

    for moment in ("requested", "confirmed"):
        assert _booking(bruno, booking)["status"] == moment
        assert _item(bruno, trip, tour)["held"] is True
        assert (remove().status_code, remove().json()["code"]) == (409, "item_booked")
        assert (requote().status_code, requote().json()["code"]) == (409, "item_booked")
        run_worker()

    # Its place in the plan can still change, and other items are not affected.
    moved = bruno.patch(
        f"/api/trips/{trip['id']}/items/{tour['id']}",
        json={"after": fado["id"]},
        headers={"If-Match": f'"{tour["version"]}"'},
    )
    assert moved.status_code == 200
    assert _item(bruno, trip, fado)["held"] is False


def test_after_a_booking_that_booked_nothing_the_item_is_free_and_the_history_remains(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control("PUT", "/booking-outcome", {"status": "failed", "times": 1})
    booking = _requested(bruno, trip, tour)
    run_worker()
    assert _item(bruno, trip, tour)["held"] is False

    removed = bruno.delete(
        f"/api/trips/{trip['id']}/items/{tour['id']}",
        headers={"If-Match": f'"{tour["version"]}"'},
    )

    assert removed.status_code == 204
    kept = _bookings(bruno, trip)
    assert [(b["id"], b["status"]) for b in kept] == [(booking["id"], "failed")]
    assert kept[0]["accepted"]["title"] == tour["title"]


def test_removing_an_item_and_booking_it_at_the_same_moment_never_leaves_a_booking_without_item(
    sign_in: SignIn, trip: dict[str, Any], bruno: TestClient, seeded_database_url: str
) -> None:
    alice = sign_in(ALICE)
    outcomes = set()
    for offer_id in (TOUR, FADO, SINTRA, HOTEL):
        item = _added(bruno, trip, offer_id)
        start = threading.Barrier(2)

        def remove(item: dict[str, Any] = item, start: threading.Barrier = start) -> Response:
            start.wait()
            return alice.delete(
                f"/api/trips/{trip['id']}/items/{item['id']}",
                headers={"If-Match": f'"{item["version"]}"'},
            )

        def book(item: dict[str, Any] = item, start: threading.Barrier = start) -> Response:
            start.wait()
            return _book(bruno, trip, item)

        with ThreadPoolExecutor(2) as pool:
            removal, booking = pool.submit(remove), pool.submit(book)
        outcome = (removal.result().status_code, booking.result().status_code)
        outcomes.add(outcome)

        # Exactly one of the two happened.
        assert outcome in {(204, 404), (409, 202)}, (removal.result().text, booking.result().text)

    orphans = run_sql(
        seeded_database_url,
        "SELECT count(*) FROM bookings b "
        "WHERE NOT EXISTS (SELECT 1 FROM itinerary_items i WHERE i.id = b.item_id)",
    )[0][0]
    assert orphans == 0


# --- Permissions --------------------------------------------------------------------------


def test_viewers_see_bookings_and_cannot_request_them(
    sign_in: SignIn, bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any]
) -> None:
    carla = sign_in(CARLA)

    refused = _book(carla, trip, tour)

    assert refused.status_code == 403
    assert refused.json()["code"] == "role_not_allowed"
    assert _bookings(carla, trip) == []

    booking = _requested(bruno, trip, tour)
    assert [b["id"] for b in _bookings(carla, trip)] == [booking["id"]]
    assert _booking(carla, booking)["status"] == "requested"
    check = carla.post(f"/api/trips/{trip['id']}/bookings/{booking['id']}/check")
    assert check.status_code == 403


def test_people_outside_the_trip_learn_nothing_about_its_bookings(
    sign_in: SignIn, bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any]
) -> None:
    booking = _requested(bruno, trip, tour)
    diego = sign_in(DIEGO)
    own_trip = diego.post("/api/trips", json=TRIP).json()

    for response in (
        _book(diego, trip, tour),
        diego.get(f"/api/trips/{trip['id']}/bookings"),
        diego.get(f"/api/trips/{trip['id']}/bookings/{booking['id']}"),
        diego.post(f"/api/trips/{trip['id']}/bookings/{booking['id']}/check"),
    ):
        assert response.status_code == 404
        assert response.json()["code"] == "trip_not_found"

    # Not through a trip of their own either.
    by_own_trip = diego.get(f"/api/trips/{own_trip['id']}/bookings/{booking['id']}")
    assert (by_own_trip.status_code, by_own_trip.json()["code"]) == (404, "booking_not_found")
    other_item = _book(diego, own_trip, tour)
    assert (other_item.status_code, other_item.json()["code"]) == (404, "item_not_found")


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="no terms"),
        pytest.param({"revision": "r"}, id="no price"),
        pytest.param({"revision": "r", "price": {"amount": 70, "currency": "USD"}}, id="float"),
        pytest.param({"revision": "", "price": {"amount": "70.00", "currency": "USD"}}, id="blank"),
    ],
)
def test_a_request_without_the_reviewed_terms_is_invalid(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any], body: dict[str, Any]
) -> None:
    response = bruno.post(f"/api/trips/{trip['id']}/items/{tour['id']}/bookings", json=body)

    assert response.status_code == 422
    assert _bookings(bruno, trip) == []


# --- US-05: the budget ------------------------------------------------------------------


def _budget(client: TestClient, trip: dict[str, Any]) -> dict[str, Any]:
    response = client.get(f"/api/trips/{trip['id']}/budget")
    assert response.status_code == 200, response.text
    budget: dict[str, Any] = response.json()
    return budget


def _line(budget: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    return next(line for line in budget["lines"] if line["item_id"] == item["id"])


def test_the_budget_tells_confirmed_in_progress_and_estimated_amounts_apart(
    bruno: TestClient,
    sign_in: SignIn,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    fado = _added(bruno, trip, FADO)
    sintra = _added(bruno, trip, SINTRA)
    _requested(bruno, trip, tour)
    run_worker()
    provider_mock.control("PUT", "/booking-outcome", {"status": "pending", "times": 1})
    pending = _requested(bruno, trip, fado)
    run_worker()

    budget = _budget(sign_in(CARLA), trip)

    assert [(line["title"], line["status"], line["price_status"]) for line in budget["lines"]] == [
        (tour["title"], "confirmed", "confirmed"),
        (fado["title"], "in_progress", "not_confirmed"),
        (sintra["title"], "estimate", "estimate"),
    ]
    assert [line["amount"] for line in budget["lines"]] == [
        _price("70.00"),
        _price("130.00"),
        _price("158.00"),
    ]
    assert _line(budget, fado)["booking_id"] == pending["id"]
    assert _line(budget, fado)["booking_status"] == "pending"
    assert _line(budget, sintra)["booking_id"] is None
    assert _line(budget, sintra)["quote_valid_until"] == sintra["valid_until"]
    assert _line(budget, tour)["quote_valid_until"] is None
    assert budget["totals"] == {
        "confirmed": _price("70.00"),
        "in_progress": _price("130.00"),
        "estimated": _price("158.00"),
        "total": _price("358.00"),
    }
    assert (budget["budget"], budget["remaining"], budget["over_budget_by"]) == (
        _price("2500.00"),
        _price("2142.00"),
        None,
    )
    assert budget["used_percent"] == "14.32"
    assert budget["per_traveler"] == [_price("179.00"), _price("179.00")]
    assert any("halves rounded up" in rule for rule in budget["rules"])
    # The itinerary's total is the same amount, item by item.
    itinerary = bruno.get(f"/api/trips/{trip['id']}/itinerary").json()
    assert itinerary["costs"]["estimated_total"] == budget["totals"]["total"]


def test_a_confirmed_amount_stays_when_provider_prices_change(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    _requested(bruno, trip, tour)
    run_worker()
    fado = _added(bruno, trip, FADO)

    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "500.00"})
    provider_mock.control("PUT", f"/offers/{FADO}", {"price": "150.00"})
    bruno.post(f"/api/trips/{trip['id']}/items/{fado['id']}/quote")

    budget = _budget(bruno, trip)
    # The estimate follows the refreshed quote; the confirmed price does not move.
    assert budget["totals"]["confirmed"] == _price("70.00")
    assert budget["totals"]["estimated"] == _price("150.00")
    assert _item(bruno, trip, tour)["price"] == _price("70.00")


def test_a_booking_that_booked_nothing_counts_as_an_estimate_again(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control("PUT", "/booking-outcome", {"status": "failed", "times": 1})
    _requested(bruno, trip, tour)
    run_worker()

    line = _line(_budget(bruno, trip), tour)

    assert (line["status"], line["booking_id"], line["amount"]) == (
        "estimate",
        None,
        _price("70.00"),
    )


def test_unknown_outcomes_count_against_the_budget_until_they_are_known(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    _fault(provider_mock, "createBooking", mode="unavailable")
    _fault(provider_mock, "getBookingByReference", mode="unavailable")
    _requested(bruno, trip, tour)
    run_worker()

    budget = _budget(bruno, trip)

    assert _line(budget, tour)["booking_status"] == "unknown"
    assert budget["totals"]["in_progress"] == _price("70.00")
    assert budget["totals"]["confirmed"] == _price("0.00")
    assert budget["totals"]["total"] == _price("70.00")


def test_accepting_changed_terms_makes_them_the_items_terms(
    bruno: TestClient,
    trip: dict[str, Any],
    tour: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "95.00"})
    current = _book(bruno, trip, tour).json()["current"]

    accepted = _book(bruno, trip, tour, revision=current["revision"], price=current["price"])

    assert accepted.status_code == 202
    item = _item(bruno, trip, tour)
    assert (item["price"], item["revision"], item["held"]) == (
        _price("95.00"),
        current["revision"],
        True,
    )
    # A change anyone holding the old version must see before writing.
    assert item["version"] == tour["version"] + 1
    run_worker()
    budget = _budget(bruno, trip)
    assert budget["totals"]["confirmed"] == _price("95.00")
    itinerary = bruno.get(f"/api/trips/{trip['id']}/itinerary").json()
    assert itinerary["costs"]["estimated_total"] == _price("95.00")


def test_booking_at_the_quoted_terms_leaves_the_item_as_it_was(
    bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any]
) -> None:
    _requested(bruno, trip, tour)

    item = _item(bruno, trip, tour)

    assert (item["version"], item["price"]) == (tour["version"], tour["price"])


def test_over_budget_and_per_traveler_shares_follow_the_rounding_rules(
    sign_in: SignIn, bruno: TestClient, trip: dict[str, Any], tour: dict[str, Any]
) -> None:
    _added(bruno, trip, FADO)
    _added(bruno, trip, SINTRA)
    alice = sign_in(ALICE)
    changed = alice.patch(
        f"/api/trips/{trip['id']}",
        json={"budget": _price("300.00"), "travelers": 3},
        headers={"If-Match": f'"{trip["version"]}"'},
    )
    assert changed.status_code == 200, changed.text

    budget = _budget(bruno, trip)

    assert budget["totals"]["total"] == _price("358.00")
    assert (budget["remaining"], budget["over_budget_by"]) == (None, _price("58.00"))
    assert budget["used_percent"] == "119.33"
    assert budget["per_traveler"] == [_price("119.34"), _price("119.33"), _price("119.33")]


def test_an_empty_trip_has_a_budget_of_nothing_spent(
    bruno: TestClient, trip: dict[str, Any]
) -> None:
    budget = _budget(bruno, trip)

    assert budget["lines"] == []
    assert budget["totals"]["total"] == _price("0.00")
    assert (budget["remaining"], budget["used_percent"]) == (_price("2500.00"), "0.00")
    assert budget["per_traveler"] == [_price("0.00"), _price("0.00")]


def test_only_participants_see_the_budget(sign_in: SignIn, trip: dict[str, Any]) -> None:
    assert sign_in(CARLA).get(f"/api/trips/{trip['id']}/budget").status_code == 200

    outsider = sign_in(DIEGO).get(f"/api/trips/{trip['id']}/budget")

    assert (outsider.status_code, outsider.json()["code"]) == (404, "trip_not_found")
