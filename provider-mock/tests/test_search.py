"""Search: fit to party and dates, complete/partial/empty/failed outcomes, validation."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.support import NOW, STAY, control, offer_ids, search

LISBON_STAYS = {
    STAY,
    "hotel-lis-baixa_20300610_20300613_p2",
    "hotel-lis-belem_20300610_20300613_p2",
}


def test_accommodation_offers_fit_the_party_and_the_window(client: TestClient) -> None:
    response = search(client)

    body = response.json()
    assert set(offer_ids(response)) == LISBON_STAYS
    assert body["partial"] is False
    assert body["warnings"] == []
    assert body["searchedAt"] == NOW
    alfama = next(offer for offer in body["offers"] if offer["id"] == STAY)
    # The price covers both travelers and all three nights.
    assert alfama["price"] == {"amount": "420.00", "currency": "USD"}
    assert alfama["travelers"] == 2
    assert alfama["startsAt"] == "2030-06-10T15:00:00+01:00"
    assert alfama["endsAt"] == "2030-06-13T11:00:00+01:00"
    assert alfama["validUntil"] == "2030-06-01T12:15:00Z"
    assert alfama["available"] is True


def test_a_larger_party_excludes_rooms_that_are_too_small(client: TestClient) -> None:
    assert offer_ids(search(client, travelers=4)) == ["hotel-lis-baixa_20300610_20300613_p4"]


@pytest.mark.parametrize("destination", ["lisbon", "LISBON", "LiSbOn"])
def test_destination_matching_is_case_insensitive(client: TestClient, destination: str) -> None:
    assert set(offer_ids(search(client, destination=destination))) == LISBON_STAYS


def test_a_minimum_stay_is_respected(client: TestClient) -> None:
    one_night = offer_ids(search(client, destination="Barcelona", endsOn="2030-06-11"))
    two_nights = offer_ids(search(client, destination="Barcelona", endsOn="2030-06-12"))

    assert not any(offer_id.startswith("hotel-bcn-gracia") for offer_id in one_night)
    assert "hotel-bcn-gracia_20300610_20300612_p2" in two_nights


def test_transport_offers_are_segments_inside_the_window(client: TestClient) -> None:
    response = search(
        client, category="transport", origin="London", startsOn="2030-06-10", endsOn="2030-06-10"
    )

    offers = response.json()["offers"]
    assert [(offer["id"], offer["price"]["amount"]) for offer in offers] == [
        ("flight-a-lon-lis-0710_20300610_p2", "258.00"),
        ("flight-c-lon-lis-1335_20300610_p2", "224.80"),
    ]
    assert offers[0]["origin"] == "London"
    assert offers[0]["startsAt"] == "2030-06-10T07:10:00+01:00"
    assert offers[0]["endsAt"] == "2030-06-10T09:55:00+01:00"


def test_activities_follow_their_weekly_schedule(client: TestClient) -> None:
    monday, wednesday = "2030-06-10", "2030-06-12"
    assert date.fromisoformat(monday).weekday() == 0

    on_monday = offer_ids(search(client, category="activity", startsOn=monday, endsOn=monday))
    on_wednesday = offer_ids(
        search(client, category="activity", startsOn=wednesday, endsOn=wednesday)
    )

    assert "tour-lis-alfama_20300610_p2" in on_monday
    assert not any(offer_id.startswith("show-lis-fado") for offer_id in on_monday)
    assert "show-lis-fado_20300612_p2" in on_wednesday


def test_an_unknown_destination_is_an_empty_complete_search(client: TestClient) -> None:
    response = search(client, destination="Atlantis")

    assert response.json() == {"offers": [], "partial": False, "warnings": [], "searchedAt": NOW}


def test_offers_that_already_started_are_not_returned(client: TestClient) -> None:
    assert offer_ids(search(client, startsOn="2030-05-20", endsOn="2030-05-25")) == []


def test_unavailable_offers_are_returned_marked_unavailable(client: TestClient) -> None:
    control(client, "PUT", f"/offers/{STAY}", {"available": False})

    offers = {offer["id"]: offer for offer in search(client).json()["offers"]}

    assert offers[STAY]["available"] is False


def test_provider_id_limits_the_search_to_one_supplier(client: TestClient) -> None:
    offers = search(client, providerId="supplier-b").json()["offers"]

    assert {offer["providerId"] for offer in offers} == {"supplier-b"}


def test_a_failed_supplier_yields_partial_results_with_a_warning(client: TestClient) -> None:
    control(client, "PUT", "/suppliers/supplier-b/fault", {"mode": "unavailable"})

    body = search(client).json()

    assert body["partial"] is True
    assert {offer["providerId"] for offer in body["offers"]} == {"supplier-a"}
    assert body["warnings"] == [
        {
            "providerId": "supplier-b",
            "code": "PROVIDER_UNAVAILABLE",
            "message": "Beacon Stays did not complete the search.",
        }
    ]


def test_a_supplier_that_times_out_is_reported(client: TestClient) -> None:
    control(client, "PUT", "/suppliers/supplier-a/fault", {"mode": "timeout", "delayMs": 50})

    body = search(client).json()

    assert body["partial"] is True
    assert [(w["providerId"], w["code"]) for w in body["warnings"]] == [
        ("supplier-a", "PROVIDER_TIMEOUT")
    ]


def test_a_fault_limited_in_times_recovers(client: TestClient) -> None:
    control(client, "PUT", "/suppliers/supplier-b/fault", {"mode": "unavailable", "times": 1})

    assert search(client).json()["partial"] is True
    assert search(client).json()["partial"] is False


def test_no_supplier_succeeding_is_a_503(client: TestClient) -> None:
    for supplier in ("supplier-a", "supplier-b"):
        control(client, "PUT", f"/suppliers/{supplier}/fault", {"mode": "unavailable"})

    response = search(client)

    assert response.status_code == 503
    assert response.json()["code"] == "PROVIDER_UNAVAILABLE"


def test_a_rate_limited_single_supplier_query_is_a_429(client: TestClient) -> None:
    control(
        client,
        "PUT",
        "/suppliers/supplier-a/fault",
        {"mode": "rate_limited", "retryAfterSeconds": 7},
    )

    response = search(client, providerId="supplier-a")

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    assert response.json()["code"] == "RATE_LIMITED"


def test_rate_limited_suppliers_in_a_multi_supplier_query_are_a_503(client: TestClient) -> None:
    for supplier in ("supplier-a", "supplier-b"):
        control(client, "PUT", f"/suppliers/{supplier}/fault", {"mode": "rate_limited"})

    assert search(client).status_code == 503


def test_a_rate_limited_search_operation_is_a_429(client: TestClient) -> None:
    control(
        client,
        "PUT",
        "/operations/searchOffers/fault",
        {"mode": "rate_limited", "retryAfterSeconds": 3},
    )

    response = search(client)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "3"


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"providerId": "supplier-z"}, id="unknown supplier"),
        pytest.param({"providerId": "supplier-c"}, id="supplier without the category"),
        pytest.param({"category": "transport"}, id="transport without origin"),
        pytest.param({"endsOn": "2030-06-09"}, id="ends before it starts"),
        pytest.param({"endsOn": "2030-07-20"}, id="window over 30 days"),
        pytest.param({"startsOn": "2030-6-10"}, id="date not YYYY-MM-DD"),
        pytest.param({"travelers": "2"}, id="travelers as a string"),
        pytest.param({"travelers": 0}, id="no travelers"),
        pytest.param({"travelers": 21}, id="too many travelers"),
        pytest.param({"origin": None}, id="null origin"),
        pytest.param({"currency": "USD"}, id="unknown property"),
        pytest.param({"category": "cruise"}, id="unknown category"),
    ],
)
def test_invalid_searches_are_rejected(client: TestClient, changes: dict[str, Any]) -> None:
    response = search(client, **changes)

    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
