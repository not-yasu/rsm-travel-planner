"""Authentication, error format and the control API's own protection."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from provider_mock.app import create_app
from provider_mock.config import Settings
from tests.support import (
    CONTROL_HEADERS,
    STAY,
    TOKEN,
    book,
    booking_request,
    by_reference,
    control,
    get_offer,
)

ROUTES = [
    ("POST", "/v1/offers/search"),
    ("GET", f"/v1/offers/{STAY}"),
    ("POST", "/v1/bookings"),
    ("GET", "/v1/bookings/booking-1"),
    ("GET", "/v1/bookings/by-reference/ref-1"),
]


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.parametrize(
    "authorization", ["", "Bearer", "Bearer wrong-token", f"Basic {TOKEN}", TOKEN]
)
def test_requests_without_a_valid_token_are_401(
    client: TestClient, method: str, path: str, authorization: str
) -> None:
    response = client.request(method, path, headers={"Authorization": authorization})

    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "UNAUTHORIZED"
    assert body["requestId"] == response.headers["X-Request-Id"]


def test_an_unknown_path_is_404_in_the_error_format(client: TestClient) -> None:
    response = client.get("/v1/nothing-here")

    assert response.status_code == 404
    assert set(response.json()) == {"code", "message", "requestId"}


def test_the_health_check_needs_no_token(client: TestClient) -> None:
    assert client.get("/healthz", headers={"Authorization": ""}).status_code == 200


@pytest.mark.parametrize("token", ["", "wrong", TOKEN])
def test_the_control_api_requires_its_own_token(client: TestClient, token: str) -> None:
    response = client.get("/_control/state", headers={"X-Control-Token": token})

    assert response.status_code == 401


def test_the_control_api_is_disabled_without_a_control_token(tmp_path: Path) -> None:
    app = create_app(Settings(database_path=tmp_path / "mock.sqlite3", control_token=None))
    with TestClient(app) as client:
        assert client.get("/_control/state", headers=CONTROL_HEADERS).status_code == 404


def test_reset_deletes_bookings(client: TestClient) -> None:
    body = booking_request(get_offer(client))
    book(client, body)

    control(client, "POST", "/reset")

    assert by_reference(client, body["clientReference"]).status_code == 404
    assert control(client, "GET", "/state")["clock"]["frozen"] is False
