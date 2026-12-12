"""Trips, sharing and permissions over HTTP (US-01, US-02, US-06; ADR-0009, ADR-0017)."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from typing import Any

import pytest
from httpx2 import Response
from sqlalchemy.exc import IntegrityError
from starlette.testclient import TestClient

from tests.conftest import make_app, run_sql
from travel_planner.access.api import CSRF_HEADER

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CARLA = "carla@example.test"
DIEGO = "diego@example.test"

TRIP: dict[str, Any] = {
    "name": "Portugal in spring",
    "destinations": ["Lisbon", "Porto"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "budget": {"amount": "2500.00", "currency": "USD"},
}

SignIn = Callable[[str], TestClient]


@pytest.fixture
def sign_in(seeded_database_url: str) -> Iterator[SignIn]:
    """Open a browser-like client signed in as a test user. Each one is its own API process."""
    with ExitStack() as stack:

        def open_client(email: str) -> TestClient:
            app = make_app(seeded_database_url, auth_dev_login=True, session_cookie_secure=False)
            client = stack.enter_context(TestClient(app, headers={CSRF_HEADER: "test"}))
            assert client.post("/api/auth/dev-login", json={"email": email}).status_code == 200
            return client

        yield open_client


def _create(client: TestClient, **changes: Any) -> dict[str, Any]:
    response = client.post("/api/trips", json=TRIP | changes)
    assert response.status_code == 201, response.text
    trip: dict[str, Any] = response.json()
    return trip


def _share(organizer: TestClient, trip_id: str, email: str, role: str) -> Response:
    return organizer.post(f"/api/trips/{trip_id}/members", json={"email": email, "role": role})


def _patch(client: TestClient, trip_id: str, version: int, **changes: Any) -> Response:
    return client.patch(f"/api/trips/{trip_id}", json=changes, headers={"If-Match": f'"{version}"'})


def _budget(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "USD"}


# --- US-01: create and return to a trip -------------------------------------------------


def test_a_created_trip_is_returned_with_its_version_and_the_creator_as_organizer(
    sign_in: SignIn,
) -> None:
    alice = sign_in(ALICE)

    response = alice.post("/api/trips", json=TRIP)

    assert response.status_code == 201
    trip = response.json()
    assert {name: trip[name] for name in TRIP} == TRIP
    assert trip["version"] == 1
    assert trip["role"] == "organizer"
    assert trip["updated_by"]["display_name"] == "Alice Martin"
    assert response.headers["etag"] == '"1"'
    assert response.headers["location"] == f"/api/trips/{trip['id']}"

    read = alice.get(response.headers["location"])
    assert read.status_code == 200
    assert read.json() == trip
    assert read.headers["etag"] == '"1"'


def test_a_trip_is_found_again_from_another_session_after_a_restart(sign_in: SignIn) -> None:
    trip = _create(sign_in(ALICE))

    # A different API process and a new sign-in: only the database connects the two.
    later = sign_in(ALICE)

    assert later.get("/api/trips").json() == [trip]
    assert later.get(f"/api/trips/{trip['id']}").json() == trip


def test_names_and_destinations_are_trimmed(sign_in: SignIn) -> None:
    trip = _create(sign_in(ALICE), name="  Lisbon  ", destinations=[" Lisbon "])

    assert trip["name"] == "Lisbon"
    assert trip["destinations"] == ["Lisbon"]


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"name": "   "}, "name"),
        ({"destinations": []}, "destinations"),
        ({"destinations": ["Lisbon", " "]}, "destinations"),
        ({"start_date": "2027-02-30"}, "start_date"),
        ({"end_date": "2027-04-09"}, "end_date"),
        ({"budget": _budget("0.00")}, "budget"),
        ({"budget": _budget("-10.00")}, "amount"),
        ({"budget": _budget("2500")}, "amount"),
        ({"budget": _budget("2500.005")}, "amount"),
        ({"budget": _budget("10000000000.00")}, "amount"),
        ({"budget": {"amount": 2500.0, "currency": "USD"}}, "amount"),
        ({"budget": {"amount": "2500.00", "currency": "EUR"}}, "currency"),
        ({"budget": "2500.00"}, "budget"),
        ({"notes": "not a field"}, "notes"),
    ],
)
def test_invalid_input_is_explained_and_nothing_is_saved(
    sign_in: SignIn, changes: dict[str, Any], field: str
) -> None:
    alice = sign_in(ALICE)

    response = alice.post("/api/trips", json=TRIP | changes)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    errors = response.json()["errors"]
    assert any(field in str(error["location"]) + error["message"] for error in errors), errors
    assert alice.get("/api/trips").json() == []


@pytest.mark.parametrize("missing", sorted(TRIP))
def test_every_field_of_a_trip_is_required(sign_in: SignIn, missing: str) -> None:
    alice = sign_in(ALICE)
    incomplete = {name: value for name, value in TRIP.items() if name != missing}

    response = alice.post("/api/trips", json=incomplete)

    assert response.status_code == 422
    assert [error["location"] for error in response.json()["errors"]] == [["body", missing]]
    assert alice.get("/api/trips").json() == []


def test_the_budget_keeps_its_exact_cents(sign_in: SignIn) -> None:
    alice = sign_in(ALICE)

    trip = _create(alice, budget=_budget("1234567.89"))

    assert alice.get(f"/api/trips/{trip['id']}").json()["budget"] == _budget("1234567.89")


# --- US-02: sharing and permissions -----------------------------------------------------


def test_the_list_has_only_the_trips_a_user_participates_in_with_their_role(
    sign_in: SignIn,
) -> None:
    alice, bruno, carla = sign_in(ALICE), sign_in(BRUNO), sign_in(CARLA)
    shared = _create(alice, name="Shared", start_date="2027-04-12")
    _create(alice, name="Private")
    own = _create(bruno, name="Bruno's own", start_date="2027-04-11")
    assert _share(alice, shared["id"], BRUNO, "viewer").status_code == 200

    listed = bruno.get("/api/trips").json()

    assert [(trip["name"], trip["role"]) for trip in listed] == [
        (own["name"], "organizer"),
        ("Shared", "viewer"),
    ]
    assert carla.get("/api/trips").json() == []


def _without_request_details(response: Response) -> dict[str, Any]:
    body: dict[str, Any] = response.json()
    return {name: value for name, value in body.items() if name not in {"request_id", "instance"}}


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/trips/{id}", None),
        ("PATCH", "/api/trips/{id}", {"name": "Mine now"}),
        ("GET", "/api/trips/{id}/members", None),
        ("POST", "/api/trips/{id}/members", {"email": CARLA, "role": "editor"}),
        ("DELETE", "/api/trips/{id}/members/{member}", None),
    ],
)
def test_a_nonparticipant_cannot_tell_a_trip_from_one_that_does_not_exist(
    sign_in: SignIn, method: str, path: str, body: dict[str, Any] | None
) -> None:
    alice, carla = sign_in(ALICE), sign_in(CARLA)
    trip = _create(alice)
    member = alice.get("/api/me").json()["id"]
    headers = {"If-Match": '"1"'}

    real = carla.request(
        method, path.format(id=trip["id"], member=member), json=body, headers=headers
    )
    absent = carla.request(
        method, path.format(id=uuid.uuid4(), member=member), json=body, headers=headers
    )

    assert real.status_code == 404
    assert real.json()["code"] == "trip_not_found"
    assert _without_request_details(real) == _without_request_details(absent)
    # And nothing happened.
    assert alice.get(f"/api/trips/{trip['id']}").json() == trip
    assert len(alice.get(f"/api/trips/{trip['id']}/members").json()) == 1


@pytest.mark.parametrize(
    ("method", "path", "body", "allowed"),
    [
        ("GET", "/api/trips/{id}", None, {"viewer", "editor", "organizer"}),
        ("GET", "/api/trips/{id}/members", None, {"viewer", "editor", "organizer"}),
        ("PATCH", "/api/trips/{id}", {"name": "Renamed"}, {"organizer"}),
        ("POST", "/api/trips/{id}/members", {"email": DIEGO, "role": "viewer"}, {"organizer"}),
        ("DELETE", "/api/trips/{id}/members/{diego}", None, {"organizer"}),
    ],
)
@pytest.mark.parametrize("role", ["viewer", "editor", "organizer"])
def test_each_request_is_allowed_only_to_the_roles_in_the_matrix(
    sign_in: SignIn,
    role: str,
    method: str,
    path: str,
    body: dict[str, Any] | None,
    allowed: set[str],
) -> None:
    alice, bruno, carla = sign_in(ALICE), sign_in(BRUNO), sign_in(CARLA)
    trip = _create(alice)
    assert _share(alice, trip["id"], BRUNO, "viewer").status_code == 200
    assert _share(alice, trip["id"], CARLA, "editor").status_code == 200
    diego = _share(alice, trip["id"], DIEGO, "viewer").json()["user"]["id"]
    client = {"viewer": bruno, "editor": carla, "organizer": alice}[role]

    response = client.request(
        method,
        path.format(id=trip["id"], diego=diego),
        json=body,
        headers={"If-Match": '"1"'},
    )

    if role in allowed:
        assert response.status_code in {200, 204}, response.text
    else:
        assert response.status_code == 403
        problem = response.json()
        assert problem["code"] == "role_not_allowed"
        assert problem["role"] == role
        assert problem["required_role"] == "organizer"
        assert f"Your role on this trip is {role}" in problem["detail"]
        # A refused request changes nothing.
        assert alice.get(f"/api/trips/{trip['id']}").json() == trip
        assert len(alice.get(f"/api/trips/{trip['id']}/members").json()) == 4


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/trips"),
        ("POST", "/api/trips"),
        ("GET", "/api/trips/{id}"),
        ("PATCH", "/api/trips/{id}"),
        ("GET", "/api/trips/{id}/members"),
        ("POST", "/api/trips/{id}/members"),
        ("DELETE", "/api/trips/{id}/members/{id}"),
    ],
)
def test_every_trip_request_needs_a_session(sign_in: SignIn, method: str, path: str) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)
    alice.cookies.clear()

    response = alice.request(method, path.format(id=trip["id"]), json=TRIP)

    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"


def test_sharing_by_email_gives_access_with_the_chosen_role(sign_in: SignIn) -> None:
    alice, bruno = sign_in(ALICE), sign_in(BRUNO)
    trip = _create(alice)
    assert bruno.get(f"/api/trips/{trip['id']}").status_code == 404

    response = _share(alice, trip["id"], "  Bruno@Example.TEST ", "editor")

    assert response.status_code == 200
    assert response.json()["role"] == "editor"
    assert response.json()["user"]["email"] == BRUNO
    assert bruno.get(f"/api/trips/{trip['id']}").json() == trip | {"role": "editor"}
    members = bruno.get(f"/api/trips/{trip['id']}/members").json()
    assert [(member["user"]["email"], member["role"]) for member in members] == [
        (ALICE, "organizer"),
        (BRUNO, "editor"),
    ]


def test_sharing_again_changes_the_role_and_repeating_it_is_harmless(sign_in: SignIn) -> None:
    alice, bruno = sign_in(ALICE), sign_in(BRUNO)
    trip = _create(alice)
    _share(alice, trip["id"], BRUNO, "editor")

    for _ in range(2):
        assert _share(alice, trip["id"], BRUNO, "viewer").status_code == 200

    assert bruno.get(f"/api/trips/{trip['id']}").json()["role"] == "viewer"
    assert len(alice.get(f"/api/trips/{trip['id']}/members").json()) == 2


def test_removing_a_participant_takes_effect_on_their_next_request(sign_in: SignIn) -> None:
    alice, bruno = sign_in(ALICE), sign_in(BRUNO)
    trip = _create(alice)
    bruno_id = _share(alice, trip["id"], BRUNO, "editor").json()["user"]["id"]
    assert bruno.get(f"/api/trips/{trip['id']}").status_code == 200

    response = alice.delete(f"/api/trips/{trip['id']}/members/{bruno_id}")

    assert response.status_code == 204
    assert bruno.get(f"/api/trips/{trip['id']}").status_code == 404
    assert bruno.get(f"/api/trips/{trip['id']}/members").status_code == 404
    assert bruno.get("/api/trips").json() == []
    again = alice.delete(f"/api/trips/{trip['id']}/members/{bruno_id}")
    assert again.status_code == 404
    assert again.json()["code"] == "member_not_found"


def test_the_organizer_cannot_be_changed_or_removed(
    sign_in: SignIn, seeded_database_url: str
) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)
    alice_id = alice.get("/api/me").json()["id"]
    bruno_id = _share(alice, trip["id"], BRUNO, "editor").json()["user"]["id"]

    demoted = _share(alice, trip["id"], ALICE, "viewer")
    removed = alice.delete(f"/api/trips/{trip['id']}/members/{alice_id}")
    promoted = _share(alice, trip["id"], BRUNO, "organizer")

    assert (demoted.status_code, demoted.json()["code"]) == (409, "organizer_is_fixed")
    assert (removed.status_code, removed.json()["code"]) == (409, "organizer_is_fixed")
    assert promoted.status_code == 422
    assert alice.get(f"/api/trips/{trip['id']}").json()["role"] == "organizer"
    # Not only the API: the database refuses a second organizer.
    with pytest.raises(IntegrityError, match="uq_trip_members_one_organizer"):
        run_sql(
            seeded_database_url,
            "UPDATE trip_members SET role = 'organizer' WHERE user_id = :user",
            user=uuid.UUID(bruno_id),
        )


def test_sharing_with_an_unknown_email_is_explained(sign_in: SignIn) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = _share(alice, trip["id"], "nobody@example.test", "viewer")

    assert response.status_code == 422
    assert response.json()["code"] == "unknown_user"
    assert len(alice.get(f"/api/trips/{trip['id']}/members").json()) == 1


def test_sharing_with_the_same_person_at_once_leaves_one_membership(sign_in: SignIn) -> None:
    trip = _create(sign_in(ALICE))
    organizers = [sign_in(ALICE) for _ in range(6)]
    start = threading.Barrier(len(organizers))

    def share(client: TestClient) -> int:
        start.wait()
        return _share(client, trip["id"], BRUNO, "editor").status_code

    with ThreadPoolExecutor(len(organizers)) as pool:
        statuses = list(pool.map(share, organizers))

    assert statuses == [200] * len(organizers)
    members = organizers[0].get(f"/api/trips/{trip['id']}/members").json()
    assert [member["role"] for member in members] == ["organizer", "editor"]


# --- US-06: edits are never lost silently -----------------------------------------------


def test_the_organizer_changes_only_the_fields_sent(sign_in: SignIn) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = _patch(alice, trip["id"], 1, destinations=["Lisbon"], budget=_budget("3000.50"))

    assert response.status_code == 200
    changed = response.json()
    assert changed["destinations"] == ["Lisbon"]
    assert changed["budget"] == _budget("3000.50")
    assert changed["version"] == 2
    assert response.headers["etag"] == '"2"'
    assert changed["updated_at"] > trip["updated_at"]
    unchanged = ("id", "name", "start_date", "end_date", "created_at", "role")
    assert {name: changed[name] for name in unchanged} == {name: trip[name] for name in unchanged}
    assert alice.get(f"/api/trips/{trip['id']}").json() == changed


def test_a_change_without_the_version_read_is_refused(sign_in: SignIn) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = alice.patch(f"/api/trips/{trip['id']}", json={"name": "Blind write"})

    assert response.status_code == 428
    assert response.json()["code"] == "precondition_required"
    assert alice.get(f"/api/trips/{trip['id']}").json() == trip


@pytest.mark.parametrize("if_match", ["1", "*", 'W/"1"', '"one"', '"1", "2"'])
def test_a_malformed_if_match_is_refused(sign_in: SignIn, if_match: str) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = alice.patch(
        f"/api/trips/{trip['id']}", json={"name": "x"}, headers={"If-Match": if_match}
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_if_match"
    assert alice.get(f"/api/trips/{trip['id']}").json() == trip


def test_a_stale_change_is_refused_and_shows_what_was_saved_and_by_whom(
    sign_in: SignIn,
) -> None:
    laptop, phone = sign_in(ALICE), sign_in(ALICE)
    trip = _create(laptop)
    saved = _patch(laptop, trip["id"], 1, budget=_budget("3000.00")).json()

    # The phone still shows version 1 and tries to save over it.
    response = _patch(phone, trip["id"], 1, name="Iberia")

    assert response.status_code == 412
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["etag"] == '"2"'
    problem = response.json()
    assert problem["code"] == "version_conflict"
    assert problem["current"] == saved
    assert "Alice Martin changed this trip" in problem["detail"]
    assert phone.get(f"/api/trips/{trip['id']}").json() == saved

    # Resolving it: apply the change again on top of the version shown.
    retried = _patch(phone, trip["id"], problem["current"]["version"], name="Iberia")
    assert retried.status_code == 200
    assert retried.json()["name"] == "Iberia"
    assert retried.json()["budget"] == _budget("3000.00")
    assert retried.json()["version"] == 3


def test_of_many_simultaneous_changes_to_one_version_exactly_one_is_saved(
    sign_in: SignIn,
) -> None:
    trip = _create(sign_in(ALICE))
    writers = [sign_in(ALICE) for _ in range(8)]
    start = threading.Barrier(len(writers))

    def save(numbered: tuple[int, TestClient]) -> Response:
        number, client = numbered
        start.wait()
        return _patch(client, trip["id"], 1, budget=_budget(f"{1000 + number}.00"))

    with ThreadPoolExecutor(len(writers)) as pool:
        responses = list(pool.map(save, enumerate(writers)))

    saved = [response for response in responses if response.status_code == 200]
    refused = [response for response in responses if response.status_code == 412]
    assert len(saved) == 1
    assert len(refused) == len(writers) - 1
    current = writers[0].get(f"/api/trips/{trip['id']}").json()
    # The trip is exactly what the one successful writer was told it saved.
    assert current == saved[0].json()
    assert current["version"] == 2
    assert all(response.json()["current"] == current for response in refused)


def test_a_change_that_would_put_the_dates_out_of_order_is_refused(sign_in: SignIn) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = _patch(alice, trip["id"], 1, end_date="2027-04-01")

    assert response.status_code == 422
    assert response.json()["code"] == "dates_out_of_order"
    assert "2027-04-01" in response.json()["detail"]
    assert alice.get(f"/api/trips/{trip['id']}").json() == trip


@pytest.mark.parametrize(
    "body",
    [{}, {"name": None}, {"budget": _budget("0.00")}, {"destinations": []}, {"version": 9}],
)
def test_an_invalid_change_is_refused(sign_in: SignIn, body: dict[str, Any]) -> None:
    alice = sign_in(ALICE)
    trip = _create(alice)

    response = alice.patch(f"/api/trips/{trip['id']}", json=body, headers={"If-Match": '"1"'})

    assert response.status_code == 422
    assert alice.get(f"/api/trips/{trip['id']}").json() == trip
