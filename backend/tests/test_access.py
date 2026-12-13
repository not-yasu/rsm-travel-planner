"""Sign-in, sessions and CSRF (ADR-0016): what a browser, a restart and a leaked table see."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from http.cookies import SimpleCookie
from typing import Any

import pytest
from starlette.testclient import TestClient

from tests.conftest import make_app, run_sql
from travel_planner.access.api import CSRF_HEADER, SESSION_COOKIE

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CSRF = {CSRF_HEADER: "test"}
PROBLEM_JSON = "application/problem+json"


def _client(database_url: str, **settings: object) -> TestClient:
    # The test client speaks plain HTTP, where a Secure cookie would never be sent back.
    options = {"auth_dev_login": True, "session_cookie_secure": False, **settings}
    return TestClient(make_app(database_url, **options))


@pytest.fixture
def client(seeded_database_url: str) -> Iterator[TestClient]:
    with _client(seeded_database_url) as test_client:
        yield test_client


def _login(client: TestClient, email: str = ALICE) -> str:
    response = client.post("/api/auth/dev-login", json={"email": email}, headers=CSRF)
    assert response.status_code == 200, response.text
    return response.cookies[SESSION_COOKIE]


def _use_token(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, token)


def _session_cookie(set_cookie: str) -> dict[str, Any]:
    morsel = SimpleCookie(set_cookie)[SESSION_COOKIE]
    return {name: value for name, value in morsel.items() if value}


def test_signing_in_starts_a_session_for_that_user(client: TestClient) -> None:
    response = client.post("/api/auth/dev-login", json={"email": ALICE}, headers=CSRF)

    assert response.status_code == 200
    assert response.json()["email"] == ALICE
    assert response.json()["display_name"] == "Alice Martin"

    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.json() == response.json()


def test_the_email_is_matched_regardless_of_case_and_spaces(client: TestClient) -> None:
    response = client.post(
        "/api/auth/dev-login", json={"email": "  Alice@Example.TEST "}, headers=CSRF
    )

    assert response.status_code == 200
    assert response.json()["email"] == ALICE


def test_without_a_session_the_current_user_is_unauthenticated(client: TestClient) -> None:
    response = client.get("/api/me")

    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["code"] == "not_authenticated"


def test_a_made_up_session_token_is_rejected(client: TestClient) -> None:
    _use_token(client, "not-a-real-session")

    assert client.get("/api/me").status_code == 401


def test_an_unknown_email_does_not_sign_in(client: TestClient) -> None:
    response = client.post(
        "/api/auth/dev-login", json={"email": "mallory@example.test"}, headers=CSRF
    )

    assert response.status_code == 401
    assert response.json()["code"] == "unknown_test_user"
    assert "set-cookie" not in response.headers
    assert client.get("/api/me").status_code == 401


def test_the_session_cookie_is_hidden_from_scripts_and_other_sites(
    seeded_database_url: str,
) -> None:
    with _client(seeded_database_url, session_ttl_hours=2) as client:
        response = client.post("/api/auth/dev-login", json={"email": ALICE}, headers=CSRF)

    set_cookie = response.headers["set-cookie"]
    assert _session_cookie(set_cookie) == {
        "path": "/",
        "max-age": "7200",
        "samesite": "lax",
        "httponly": True,
    }


def test_the_session_cookie_is_secure_unless_configured_otherwise(
    seeded_database_url: str,
) -> None:
    with TestClient(make_app(seeded_database_url, auth_dev_login=True)) as client:
        response = client.post("/api/auth/dev-login", json={"email": ALICE}, headers=CSRF)

    assert _session_cookie(response.headers["set-cookie"])["secure"] is True


def test_only_a_hash_of_the_session_token_is_stored(
    client: TestClient, seeded_database_url: str
) -> None:
    token = _login(client)

    rows = run_sql(seeded_database_url, "SELECT token_hash FROM sessions")

    assert [bytes(row.token_hash) for row in rows] == [hashlib.sha256(token.encode()).digest()]
    dump = run_sql(seeded_database_url, "SELECT sessions::text AS row FROM sessions")
    assert token not in dump[0].row


def test_a_session_survives_an_api_restart(seeded_database_url: str) -> None:
    with _client(seeded_database_url) as before:
        token = _login(before)

    # A new process: nothing is left in memory, only the cookie and the database.
    with _client(seeded_database_url) as after:
        _use_token(after, token)
        response = after.get("/api/me")

    assert response.status_code == 200
    assert response.json()["email"] == ALICE


def test_signing_out_ends_the_session_even_for_a_copied_token(client: TestClient) -> None:
    token = _login(client)

    response = client.post("/api/auth/logout", headers=CSRF)

    assert response.status_code == 204
    assert _session_cookie(response.headers["set-cookie"])["max-age"] == "0"
    assert client.get("/api/me").status_code == 401
    # Clearing the cookie is not enough: the token itself must stop working.
    _use_token(client, token)
    assert client.get("/api/me").status_code == 401


def test_signing_out_without_a_session_succeeds(client: TestClient) -> None:
    assert client.post("/api/auth/logout", headers=CSRF).status_code == 204


def test_an_expired_session_is_rejected(client: TestClient, seeded_database_url: str) -> None:
    _login(client)
    assert client.get("/api/me").status_code == 200

    run_sql(seeded_database_url, "UPDATE sessions SET expires_at = now() - interval '1 second'")

    assert client.get("/api/me").status_code == 401


def test_a_session_expires_after_the_configured_lifetime(seeded_database_url: str) -> None:
    with _client(seeded_database_url, session_ttl_hours=3) as client:
        _login(client)

    (row,) = run_sql(
        seeded_database_url,
        "SELECT extract(epoch FROM expires_at - created_at)::int AS lifetime FROM sessions",
    )
    assert row.lifetime == 3 * 3600


def test_signing_in_again_replaces_the_browser_session_and_drops_expired_ones(
    client: TestClient, seeded_database_url: str
) -> None:
    expired = _login(client)
    client.cookies.clear()
    run_sql(seeded_database_url, "UPDATE sessions SET expires_at = now() - interval '1 second'")
    replaced = _login(client)

    current = _login(client, BRUNO)

    assert client.get("/api/me").json()["email"] == BRUNO
    for token in (expired, replaced):
        _use_token(client, token)
        assert client.get("/api/me").status_code == 401
    # Nothing accumulates: the expired row went when Alice signed in again, and the
    # session this browser had went when it signed in as Bruno.
    rows = run_sql(seeded_database_url, "SELECT token_hash FROM sessions")
    assert [bytes(row.token_hash) for row in rows] == [hashlib.sha256(current.encode()).digest()]


def test_sessions_on_other_devices_are_independent(seeded_database_url: str) -> None:
    with _client(seeded_database_url) as laptop, _client(seeded_database_url) as phone:
        _login(laptop)
        _login(phone)

        laptop.post("/api/auth/logout", headers=CSRF)

        assert laptop.get("/api/me").status_code == 401
        assert phone.get("/api/me").status_code == 200


@pytest.mark.parametrize("path", ["/api/auth/dev-login", "/api/auth/logout"])
def test_state_changing_requests_need_the_csrf_header(client: TestClient, path: str) -> None:
    _login(client)

    # What a form on another site could send: the cookie, but no custom header.
    response = client.post(path, json={"email": BRUNO})

    assert response.status_code == 403
    assert response.headers["content-type"] == PROBLEM_JSON
    assert response.json()["code"] == "csrf_header_required"
    assert client.get("/api/me").json()["email"] == ALICE


def test_the_development_login_is_absent_unless_enabled(seeded_database_url: str) -> None:
    with TestClient(make_app(seeded_database_url)) as client:
        login = client.post("/api/auth/dev-login", json={"email": ALICE}, headers=CSRF)
        users = client.get("/api/auth/dev-users")

    assert login.status_code == 404
    assert "set-cookie" not in login.headers
    assert users.status_code == 404
    assert run_sql(seeded_database_url, "SELECT 1 FROM sessions") == []


def test_the_test_users_can_be_listed_to_choose_one(client: TestClient) -> None:
    response = client.get("/api/auth/dev-users")

    assert response.status_code == 200
    assert [user["email"] for user in response.json()] == [
        "alice@example.test",
        "bruno@example.test",
        "carla@example.test",
        "diego@example.test",
    ]


def test_requests_of_a_signed_in_user_are_logged_with_the_user_id(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    _login(client)
    formatter = logging.getLogger().handlers[0].formatter
    assert formatter is not None

    with caplog.at_level(logging.INFO, logger="travel_planner.http"):
        user_id = client.get("/api/me").json()["id"]

    request_logs = [
        json.loads(formatter.format(record))
        for record in caplog.records
        if record.name == "travel_planner.http"
    ]
    assert [log["user_id"] for log in request_logs if log["path"] == "/api/me"] == [user_id]


def _seed_command(database_url: str, *, enabled: bool) -> subprocess.CompletedProcess[str]:
    environment = {
        **os.environ,
        "DATABASE_URL": database_url,
        "AUTH_DEV_LOGIN": "true" if enabled else "false",
    }
    # The travel-planner-seed entry point, run with this interpreter. Fixed command.
    return subprocess.run(
        [sys.executable, "-c", "from travel_planner.app import seed; seed()"],
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_seed_command_can_run_repeatedly_and_keeps_user_ids(
    migrated_database_url: str,
) -> None:
    assert _seed_command(migrated_database_url, enabled=True).returncode == 0
    first = run_sql(migrated_database_url, "SELECT id, email FROM users ORDER BY email")

    again = _seed_command(migrated_database_url, enabled=True)

    assert again.returncode == 0, again.stderr
    assert run_sql(migrated_database_url, "SELECT id, email FROM users ORDER BY email") == first
    assert len(first) == 4


def test_the_seed_command_refuses_where_the_development_login_is_off(
    migrated_database_url: str,
) -> None:
    result = _seed_command(migrated_database_url, enabled=False)

    assert result.returncode != 0
    assert "AUTH_DEV_LOGIN" in result.stderr
    assert run_sql(migrated_database_url, "SELECT 1 FROM users") == []
