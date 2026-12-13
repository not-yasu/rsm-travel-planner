"""Problem details, request ids and request logs."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from starlette.testclient import TestClient

from tests.conftest import make_app
from travel_planner.problems import Problem


class SecretLeakError(RuntimeError):
    pass


def _boom() -> None:
    raise SecretLeakError("connection string postgres://secret@internal")


def _conflict() -> None:
    raise Problem(
        409,
        "The trip changed since you loaded it.",
        title="Version conflict",
        type_="https://travel-planner.example/problems/version-conflict",
        extra={"current_version": 4},
        headers={"ETag": '"4"'},
    )


def _item(number: int) -> dict[str, int]:
    return {"number": number}


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = make_app()
    app.add_api_route("/boom", _boom)
    app.add_api_route("/conflict", _conflict)
    app.add_api_route("/items/{number}", _item)
    with TestClient(app) as test_client:
        yield test_client


def _render(record: logging.LogRecord) -> dict[str, Any]:
    """Format a captured record as the configured handler writes it."""
    formatter = logging.getLogger().handlers[0].formatter
    assert formatter is not None
    line: dict[str, Any] = json.loads(formatter.format(record))
    return line


def _assert_problem(response: Any, status: int) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["status"] == status
    assert body["request_id"] == response.headers["x-request-id"]
    return body


def test_unknown_route_is_a_problem(client: TestClient) -> None:
    body = _assert_problem(client.get("/nowhere"), 404)

    assert body["type"] == "about:blank"
    assert body["title"] == "Not Found"
    assert body["instance"] == "/nowhere"
    assert "detail" not in body


def test_method_not_allowed_keeps_the_allow_header(client: TestClient) -> None:
    response = client.post("/healthz")

    _assert_problem(response, 405)
    assert response.headers["allow"] == "GET"


def test_validation_errors_list_each_field(client: TestClient) -> None:
    body = _assert_problem(client.get("/items/not-a-number"), 422)

    assert body["errors"] == [
        {
            "location": ["path", "number"],
            "message": "Input should be a valid integer, unable to parse string as an integer",
            "type": "int_parsing",
        }
    ]


def test_application_problem_keeps_its_type_extensions_and_headers(client: TestClient) -> None:
    response = client.get("/conflict")
    body = _assert_problem(response, 409)

    assert body["type"] == "https://travel-planner.example/problems/version-conflict"
    assert body["title"] == "Version conflict"
    assert body["detail"] == "The trip changed since you loaded it."
    assert body["current_version"] == 4
    assert response.headers["etag"] == '"4"'


def test_unexpected_error_is_logged_but_not_disclosed(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client.get("/boom")
    body = _assert_problem(response, 500)

    assert "secret" not in response.text
    assert "SecretLeakError" not in response.text
    [error] = [record for record in caplog.records if record.levelno == logging.ERROR]
    logged = _render(error)
    assert logged["request_id"] == body["request_id"]
    assert "SecretLeakError: connection string" in logged["exception"]


def test_valid_incoming_request_id_is_kept(client: TestClient) -> None:
    response = client.get("/healthz", headers={"X-Request-Id": "frontend-7f3a.1"})

    assert response.headers["x-request-id"] == "frontend-7f3a.1"


@pytest.mark.parametrize("incoming", ["has spaces", "x" * 65, "<script>"])
def test_unsafe_incoming_request_id_is_replaced(client: TestClient, incoming: str) -> None:
    response = client.get("/nowhere", headers={"X-Request-Id": incoming})

    assert response.headers["x-request-id"] != incoming
    assert len(response.headers["x-request-id"]) == 32
    assert response.json()["request_id"] == response.headers["x-request-id"]


def test_each_request_is_logged_as_json_with_its_request_id(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    response = client.get("/items/7")

    [record] = [
        r for r in caplog.records if isinstance(r.msg, dict) and r.msg["event"] == "request"
    ]
    line = _render(record)
    assert line["request_id"] == response.headers["x-request-id"]
    assert line["method"] == "GET"
    assert line["path"] == "/items/7"
    assert line["status"] == 200
    assert line["level"] == "info"
    assert "timestamp" in line
