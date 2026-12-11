"""Constants and helpers shared by the provider mock tests."""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient
from httpx2 import Response

TOKEN = "travel-demo-token"
OTHER_TOKEN = "other-caller-token"
CONTROL_TOKEN = "test-control-token"
CONTROL_HEADERS = {"X-Control-Token": CONTROL_TOKEN}
NOW = "2030-06-01T12:00:00Z"
# Alfama Riverside Hotel, three nights from 2030-06-10, two travelers: 3 x 140.00 = 420.00.
STAY = "hotel-lis-alfama_20300610_20300613_p2"


def control(client: TestClient, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    response = client.request(method, f"/_control{path}", json=body, headers=CONTROL_HEADERS)
    assert response.status_code < 300, response.text
    return response.json() if response.content else None


def search(client: TestClient, **changes: Any) -> Response:
    body = {
        "category": "accommodation",
        "destination": "Lisbon",
        "startsOn": "2030-06-10",
        "endsOn": "2030-06-13",
        "travelers": 2,
    } | changes
    return client.post("/v1/offers/search", json=body)


def offer_ids(response: Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [offer["id"] for offer in response.json()["offers"]]


def get_offer(client: TestClient, offer_id: str = STAY) -> dict[str, Any]:
    response = client.get(f"/v1/offers/{offer_id}")
    assert response.status_code == 200, response.text
    offer: dict[str, Any] = response.json()
    return offer


def booking_request(
    offer: dict[str, Any], reference: str = "trip-1-item-1-attempt-1", **changes: Any
) -> dict[str, Any]:
    return {
        "clientReference": reference,
        "offerId": offer["id"],
        "expectedOfferRevision": offer["revision"],
        "expectedPrice": offer["price"],
    } | changes


def book(
    client: TestClient, body: dict[str, Any], key: str = "key-1", token: str | None = None
) -> Response:
    headers = {"Idempotency-Key": key}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/v1/bookings", json=body, headers=headers)


def by_reference(client: TestClient, reference: str) -> Response:
    return client.get(f"/v1/bookings/by-reference/{reference}")


def wait_for_reference(client: TestClient, reference: str, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = by_reference(client, reference)
        if response.status_code == 200:
            booking: dict[str, Any] = response.json()
            return booking
        time.sleep(0.05)
    raise AssertionError(f"booking {reference} not visible after {timeout}s")
