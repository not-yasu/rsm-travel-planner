"""Offer quotes: revisions change with terms, expired quotes are refreshed."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from tests.support import STAY, control, get_offer, search


def test_an_offer_matches_its_search_result(client: TestClient) -> None:
    from_search = next(offer for offer in search(client).json()["offers"] if offer["id"] == STAY)

    assert get_offer(client) == from_search


def test_an_expired_quote_is_refreshed_with_a_new_revision(client: TestClient) -> None:
    first = get_offer(client)

    control(client, "POST", "/clock/advance", {"seconds": 899})
    assert get_offer(client) == first

    control(client, "POST", "/clock/advance", {"seconds": 1})
    refreshed = get_offer(client)
    assert refreshed["revision"] != first["revision"]
    assert refreshed["validUntil"] == "2030-06-01T12:30:00Z"
    assert refreshed["price"] == first["price"]


def test_a_price_change_issues_a_new_revision(client: TestClient) -> None:
    first = get_offer(client)

    changed = control(client, "PUT", f"/offers/{STAY}", {"price": "455.00"})

    assert changed["price"] == {"amount": "455.00", "currency": "USD"}
    assert changed["revision"] != first["revision"]
    assert get_offer(client) == changed


def test_an_unavailable_offer_is_returned_with_available_false(client: TestClient) -> None:
    first = get_offer(client)

    control(client, "PUT", f"/offers/{STAY}", {"available": False})

    offer = get_offer(client)
    assert offer["available"] is False
    assert offer["revision"] != first["revision"]


def test_an_offer_that_already_started_is_unavailable(client: TestClient) -> None:
    control(client, "PUT", "/clock", {"now": "2030-06-11T00:00:00Z", "frozen": True})

    assert get_offer(client)["available"] is False


@pytest.mark.parametrize(
    "offer_id",
    [
        pytest.param("unknown", id="unknown"),
        pytest.param("hotel-lis-alfama_20300610_20300610_p2", id="zero nights"),
        pytest.param("hotel-lis-alfama_20300610_20300613_p3", id="party too large"),
        pytest.param("hotel-lis-alfama_20300610_20300613_p02", id="non-canonical"),
        pytest.param("hotel-lis-alfama_20300631_20300702_p2", id="impossible date"),
        pytest.param("flight-a-lon-lis-0710_20300610_20300611_p2", id="wrong shape"),
        pytest.param("x" * 200, id="too long"),
    ],
)
def test_ids_that_name_no_offer_are_404(client: TestClient, offer_id: str) -> None:
    response = client.get(f"/v1/offers/{offer_id}")

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_an_unavailable_operation_is_a_503_until_it_recovers(client: TestClient) -> None:
    control(client, "PUT", "/operations/getOffer/fault", {"mode": "unavailable", "times": 1})

    assert client.get(f"/v1/offers/{STAY}").status_code == 503
    assert client.get(f"/v1/offers/{STAY}").status_code == 200
