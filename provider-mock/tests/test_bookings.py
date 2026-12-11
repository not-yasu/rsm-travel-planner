"""Bookings: atomic validation, idempotent retries, outcomes, scoping, durability."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from provider_mock.app import create_app
from provider_mock.config import Settings
from tests.support import (
    CONTROL_HEADERS,
    NOW,
    OTHER_TOKEN,
    STAY,
    TOKEN,
    book,
    booking_request,
    by_reference,
    control,
    get_offer,
    wait_for_reference,
)

REFERENCE = "trip-1-item-1-attempt-1"


def test_an_accepted_booking_snapshots_the_reviewed_offer(client: TestClient) -> None:
    offer = get_offer(client)

    response = book(client, booking_request(offer))

    assert response.status_code == 201
    booking = response.json()
    assert booking["status"] == "confirmed"
    assert booking["clientReference"] == REFERENCE
    assert booking["offer"] == offer
    assert booking["createdAt"] == booking["updatedAt"] == NOW
    assert "failure" not in booking
    assert client.get(f"/v1/bookings/{booking['id']}").json() == booking
    assert by_reference(client, REFERENCE).json() == booking


def test_a_retry_with_the_same_key_replays_the_booking(client: TestClient) -> None:
    body = booking_request(get_offer(client))
    created = book(client, body).json()

    replay = book(client, body)

    assert replay.status_code == 200
    assert replay.json() == created


def test_property_order_and_whitespace_do_not_change_the_request(client: TestClient) -> None:
    body = booking_request(get_offer(client))
    created = book(client, body).json()

    reordered = json.dumps(dict(reversed(list(body.items()))), indent=4)
    replay = client.post(
        "/v1/bookings",
        content=reordered,
        headers={"Idempotency-Key": "key-1", "Content-Type": "application/json"},
    )

    assert replay.status_code == 200
    assert replay.json()["id"] == created["id"]


def test_a_replay_returns_the_original_booking_after_the_quote_changes(
    client: TestClient,
) -> None:
    body = booking_request(get_offer(client))
    created = book(client, body).json()
    control(client, "PUT", f"/offers/{STAY}", {"price": "999.00"})
    control(client, "POST", "/clock/advance", {"seconds": 3600})

    replay = book(client, body)

    assert replay.status_code == 200
    assert replay.json() == created
    assert replay.json()["offer"]["price"]["amount"] == "420.00"


def test_the_same_key_with_a_different_body_is_a_conflict(client: TestClient) -> None:
    offer = get_offer(client)
    book(client, booking_request(offer))

    response = book(client, booking_request(offer, reference="another-reference"))

    assert response.status_code == 409
    assert response.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert by_reference(client, "another-reference").status_code == 404


def test_a_new_key_with_a_used_reference_is_a_conflict(client: TestClient) -> None:
    body = booking_request(get_offer(client))
    created = book(client, body).json()

    response = book(client, body, key="key-2")

    assert response.status_code == 409
    assert response.json()["code"] == "REFERENCE_CONFLICT"
    assert by_reference(client, REFERENCE).json()["id"] == created["id"]


def test_a_changed_price_is_rejected_without_booking(client: TestClient) -> None:
    offer = get_offer(client)
    wrong_price = {"amount": "400.00", "currency": "USD"}

    response = book(client, booking_request(offer, expectedPrice=wrong_price))

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"
    assert by_reference(client, REFERENCE).status_code == 404


def test_a_stale_revision_is_rejected(client: TestClient) -> None:
    reviewed = get_offer(client)
    current = control(client, "PUT", f"/offers/{STAY}", {"price": "455.00"})

    response = book(client, booking_request(reviewed))

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"
    assert response.json()["details"]["currentRevision"] == current["revision"]


def test_an_expired_quote_is_rejected(client: TestClient) -> None:
    reviewed = get_offer(client)
    control(client, "POST", "/clock/advance", {"seconds": 900})

    response = book(client, booking_request(reviewed))

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"


def test_an_unavailable_offer_is_rejected(client: TestClient) -> None:
    reviewed = get_offer(client)
    control(client, "PUT", f"/offers/{STAY}", {"available": False})

    response = book(client, booking_request(reviewed))

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_UNAVAILABLE"
    assert by_reference(client, REFERENCE).status_code == 404


def test_a_rejected_request_does_not_consume_its_key(client: TestClient) -> None:
    reviewed = get_offer(client)
    current = control(client, "PUT", f"/offers/{STAY}", {"price": "455.00"})
    assert book(client, booking_request(reviewed)).status_code == 409

    response = book(client, booking_request(current))

    assert response.status_code == 201
    assert response.json()["offer"]["price"]["amount"] == "455.00"


def test_an_unknown_offer_is_404(client: TestClient) -> None:
    body = booking_request(
        {"id": "unknown", "revision": "r", "price": {"amount": "1.00", "currency": "USD"}}
    )

    assert book(client, body).status_code == 404


def test_the_idempotency_key_is_required(client: TestClient) -> None:
    response = client.post("/v1/bookings", json=booking_request(get_offer(client)))

    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"


def test_concurrent_identical_requests_create_exactly_one_booking(client: TestClient) -> None:
    body = booking_request(get_offer(client))

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: book(client, body), range(8)))

    assert sorted(response.status_code for response in responses) == [200] * 7 + [201]
    assert len({response.json()["id"] for response in responses}) == 1


def test_concurrent_requests_for_one_reference_book_it_once(client: TestClient) -> None:
    body = booking_request(get_offer(client))

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda i: book(client, body, key=f"key-{i}"), range(8)))

    assert sorted(response.status_code for response in responses) == [201] + [409] * 7
    conflicts = {response.json()["code"] for response in responses if response.status_code == 409}
    assert conflicts == {"REFERENCE_CONFLICT"}


def test_a_pending_booking_resolves_to_its_scheduled_outcome(client: TestClient) -> None:
    control(
        client,
        "PUT",
        "/booking-outcome",
        {"status": "pending", "pendingSeconds": 60, "resolvesTo": "confirmed", "times": 1},
    )
    created = book(client, booking_request(get_offer(client))).json()
    assert created["status"] == "pending"
    assert client.get(f"/v1/bookings/{created['id']}").json()["status"] == "pending"

    control(client, "POST", "/clock/advance", {"seconds": 60})

    resolved = client.get(f"/v1/bookings/{created['id']}").json()
    assert resolved["status"] == "confirmed"
    assert resolved["createdAt"] == NOW
    assert resolved["updatedAt"] == "2030-06-01T12:01:00Z"
    assert resolved["offer"] == created["offer"]


def test_a_failed_booking_is_replayed_as_failed_and_never_replaced(client: TestClient) -> None:
    control(client, "PUT", "/booking-outcome", {"status": "failed"})
    body = booking_request(get_offer(client))

    created = book(client, body)

    assert created.status_code == 201
    assert created.json()["status"] == "failed"
    assert created.json()["failure"]["code"] == "SUPPLIER_DECLINED"
    assert book(client, body).json() == created.json()
    assert book(client, body, key="key-2").json()["code"] == "REFERENCE_CONFLICT"


def test_final_outcomes_never_change(client: TestClient) -> None:
    control(client, "PUT", "/booking-outcome", {"status": "pending"})
    created = book(client, booking_request(get_offer(client))).json()

    resolved = control(client, "POST", f"/bookings/{created['id']}/resolve", {"status": "failed"})
    again = client.post(
        f"/_control/bookings/{created['id']}/resolve",
        json={"status": "confirmed"},
        headers=CONTROL_HEADERS,
    )

    assert resolved["status"] == "failed"
    assert again.status_code == 409
    assert client.get(f"/v1/bookings/{created['id']}").json()["status"] == "failed"


def test_bookings_are_scoped_to_the_caller(client: TestClient) -> None:
    body = booking_request(get_offer(client))
    mine = book(client, body).json()
    other = {"Authorization": f"Bearer {OTHER_TOKEN}"}

    assert client.get(f"/v1/bookings/{mine['id']}", headers=other).status_code == 404
    assert client.get(f"/v1/bookings/by-reference/{REFERENCE}", headers=other).status_code == 404
    theirs = book(client, body, token=OTHER_TOKEN)
    assert theirs.status_code == 201
    assert theirs.json()["id"] != mine["id"]


def test_bookings_and_keys_survive_a_restart(settings: Settings, client: TestClient) -> None:
    body = booking_request(get_offer(client))
    created = book(client, body).json()

    restarted_app = create_app(settings)
    with TestClient(restarted_app, headers={"Authorization": f"Bearer {TOKEN}"}) as restarted:
        assert restarted.get(f"/v1/bookings/{created['id']}").json() == created
        replay = book(restarted, body)
        assert replay.status_code == 200
        assert replay.json() == created


def test_a_booking_committed_before_a_lost_response_is_found(client: TestClient) -> None:
    control(
        client,
        "PUT",
        "/operations/createBooking/fault",
        {"mode": "hang_after_commit", "delayMs": 1500, "times": 1},
    )
    body = booking_request(get_offer(client))

    with ThreadPoolExecutor(max_workers=1) as pool:
        in_flight = pool.submit(book, client, body)
        found = wait_for_reference(client, REFERENCE, timeout=1.0)
        assert not in_flight.done(), "the create response should still be held back"
        response = in_flight.result(timeout=10)

    assert response.status_code == 201
    assert response.json() == found


def test_an_unavailable_provider_creates_nothing_and_a_retry_succeeds(client: TestClient) -> None:
    control(client, "PUT", "/operations/createBooking/fault", {"mode": "unavailable", "times": 1})
    body = booking_request(get_offer(client))

    assert book(client, body).status_code == 503
    assert by_reference(client, REFERENCE).status_code == 404
    assert book(client, body).status_code == 201
