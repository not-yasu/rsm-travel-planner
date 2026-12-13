"""Live updates (ADR-0008, ADR-0035) over a real HTTP server.

Streams are read from an API served by uvicorn, as a browser would; changes are made
through other API instances and the worker, so every notice crosses PostgreSQL between
processes. Connection loss, slow clients and shutdown are injected, not simulated.
"""

from __future__ import annotations

import asyncio
import json
import queue
import signal
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import asyncpg
import httpx2
import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy import make_url
from starlette.testclient import TestClient

from tests.conftest import (
    ProviderMock,
    SignIn,
    make_app,
    run_sql,
    signed_in_clients,
    work,
)
from travel_planner import live
from travel_planner.access.api import CSRF_HEADER
from travel_planner.app import Server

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
TOUR = "tour-lis-alfama_20270411_p2"
HEARTBEAT = 0.3
# What a notice may carry: never the record's data.
NOTICE_FIELDS = {"id", "version", "deleted"}


@dataclass(frozen=True)
class Event:
    name: str
    data: dict[str, Any]


END = Event("<end>", {})


class Stream:
    """A trip's event stream, read in the background as an EventSource would."""

    def __init__(self, base_url: str, cookies: httpx2.Cookies, trip_id: str) -> None:
        self.status: int | None = None
        self._events: queue.Queue[Event] = queue.Queue()
        self._stop = threading.Event()
        self._opened = threading.Event()
        self._thread = threading.Thread(
            target=self._read, args=(base_url, cookies, trip_id), daemon=True
        )
        self._thread.start()
        assert self._opened.wait(10), "the stream did not answer"

    def _read(self, base_url: str, cookies: httpx2.Cookies, trip_id: str) -> None:
        with (
            httpx2.Client(base_url=base_url, cookies=cookies, timeout=10) as client,
            client.stream("GET", f"/api/trips/{trip_id}/events") as response,
        ):
            self.status = response.status_code
            self._opened.set()
            name, data = "message", ""
            for line in response.iter_lines():
                if self._stop.is_set():
                    return
                if line.startswith("event: "):
                    name = line.removeprefix("event: ")
                elif line.startswith("data: "):
                    data = line.removeprefix("data: ")
                elif line == "" and data:
                    self._events.put(Event(name, json.loads(data)))
                    name, data = "message", ""
        self._events.put(END)

    def next(self, within: float = 10) -> Event:
        try:
            return self._events.get(timeout=within)
        except queue.Empty:
            raise AssertionError(f"no event within {within} seconds") from None

    def until(self, name: str, within: float = 10) -> Event:
        """The next event called ``name``, skipping others."""
        deadline = time.monotonic() + within
        while (left := deadline - time.monotonic()) > 0:
            event = self.next(left)
            if event.name == name:
                return event
            assert event is not END, f"the stream ended before {name}"
        raise AssertionError(f"no {name} within {within} seconds")

    def quiet(self, seconds: float) -> list[Event]:
        """Every event during the next ``seconds``."""
        seen: list[Event] = []
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            try:
                seen.append(self._events.get(timeout=left))
            except queue.Empty:
                break
        return seen

    def close(self) -> None:
        self._stop.set()
        self._thread.join(5)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@dataclass
class Served:
    url: str
    app: FastAPI
    server: Server
    thread: threading.Thread

    def sign_in(self, email: str) -> httpx2.Cookies:
        with httpx2.Client(base_url=self.url, headers={CSRF_HEADER: "test"}) as client:
            response = client.post("/api/auth/dev-login", json={"email": email})
            assert response.status_code == 200, response.text
            return client.cookies

    def open(self, email: str, trip: dict[str, Any]) -> Stream:
        return self.stream(self.sign_in(email), trip)

    def stream(self, cookies: httpx2.Cookies, trip: dict[str, Any]) -> Stream:
        return Stream(self.url, cookies, trip["id"])


@contextmanager
def served(database_url: str, **settings: Any) -> Iterator[Served]:
    """The API served by uvicorn in a thread, as its own process would be."""
    app = make_app(
        database_url,
        auth_dev_login=True,
        session_cookie_secure=False,
        live_heartbeat_seconds=HEARTBEAT,
        **settings,
    )

    port = _free_port()
    config = uvicorn.Config(
        app, host="127.0.0.1", port=port, log_config=None, timeout_graceful_shutdown=30
    )
    server = Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert thread.is_alive(), "the server stopped while starting"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.05)
    hub: live.Hub = app.state.hub
    while not hub.listening.is_set():
        assert time.monotonic() < deadline, "the hub is not listening"
        time.sleep(0.05)
    try:
        yield Served(f"http://127.0.0.1:{port}", app, server, thread)
    finally:
        server.should_exit = True
        hub.close_threadsafe()
        thread.join(30)


@pytest.fixture
def sign_in(seeded_database_url: str, provider_mock: ProviderMock) -> Iterator[SignIn]:
    with signed_in_clients(seeded_database_url, **provider_mock.settings) as open_client:
        yield open_client


@pytest.fixture
def api(seeded_database_url: str, provider_mock: ProviderMock) -> Iterator[Served]:
    with served(seeded_database_url, **provider_mock.settings) as server:
        yield server


@pytest.fixture
def trip(sign_in: SignIn) -> dict[str, Any]:
    """Alice's trip, with Bruno as editor and Carla as viewer."""
    return _trip(sign_in(ALICE), editors=(BRUNO,), viewers=(CARLA,))


def _trip(
    alice: TestClient, *, editors: tuple[str, ...] = (), viewers: tuple[str, ...] = ()
) -> dict[str, Any]:
    response = alice.post("/api/trips", json=TRIP)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    for emails, role in ((editors, "editor"), (viewers, "viewer")):
        for email in emails:
            shared = alice.post(
                f"/api/trips/{created['id']}/members", json={"email": email, "role": role}
            )
            assert shared.status_code == 200, shared.text
    return created


def _member_id(client: TestClient, trip: dict[str, Any], email: str) -> str:
    members = client.get(f"/api/trips/{trip['id']}/members").json()
    member_id: str = next(
        member["user"]["id"] for member in members if member["user"]["email"] == email
    )
    return member_id


def _added(client: TestClient, trip: dict[str, Any], offer_id: str = TOUR) -> dict[str, Any]:
    response = client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": offer_id})
    assert response.status_code == 201, response.text
    item: dict[str, Any] = response.json()
    return item


def _renamed(client: TestClient, trip: dict[str, Any], name: str) -> dict[str, Any]:
    current = client.get(f"/api/trips/{trip['id']}").json()
    response = client.patch(
        f"/api/trips/{trip['id']}",
        json={"name": name},
        headers={"If-Match": f'"{current["version"]}"'},
    )
    assert response.status_code == 200, response.text
    renamed: dict[str, Any] = response.json()
    return renamed


def _notice(event: Event) -> dict[str, Any]:
    """The event's data, checked to carry nothing but identifiers."""
    assert set(event.data) <= NOTICE_FIELDS, event.data
    return event.data


def test_a_stream_starts_ready_and_names_each_change_once_saved(
    api: Served, sign_in: SignIn, trip: dict[str, Any]
) -> None:
    stream = api.open(CARLA, trip)
    assert stream.status == 200
    assert stream.next().name == "ready"
    bruno, alice = sign_in(BRUNO), sign_in(ALICE)

    item = _added(bruno, trip)
    assert _notice(stream.until("item.changed")) == {"id": item["id"], "version": 1}

    moved = bruno.patch(
        f"/api/trips/{trip['id']}/items/{item['id']}",
        json={"after": None},
        headers={"If-Match": f'"{item["version"]}"'},
    )
    assert moved.status_code == 200, moved.text
    assert _notice(stream.until("item.changed")) == {"id": item["id"], "version": 2}

    renamed = _renamed(alice, trip, "Lisbon, again")
    assert _notice(stream.until("trip.changed")) == {
        "id": trip["id"],
        "version": renamed["version"],
    }

    removed = bruno.delete(
        f"/api/trips/{trip['id']}/items/{item['id']}", headers={"If-Match": '"2"'}
    )
    assert removed.status_code == 204, removed.text
    assert _notice(stream.until("item.changed")) == {
        "id": item["id"],
        "version": 2,
        "deleted": True,
    }
    stream.close()


def test_bookings_and_documents_moved_by_the_worker_reach_the_stream(
    api: Served,
    sign_in: SignIn,
    trip: dict[str, Any],
    seeded_database_url: str,
    provider_mock: ProviderMock,
) -> None:
    stream = api.open(CARLA, trip)
    stream.until("ready")
    bruno = sign_in(BRUNO)
    item = _added(bruno, trip)
    booked = bruno.post(
        f"/api/trips/{trip['id']}/items/{item['id']}/bookings",
        json={"revision": item["revision"], "price": item["price"]},
    )
    assert booked.status_code == 202, booked.text
    booking = booked.json()
    assert _notice(stream.until("booking.changed"))["id"] == booking["id"]
    requested = bruno.post(f"/api/trips/{trip['id']}/documents")
    assert requested.status_code == 202, requested.text
    document = requested.json()
    assert _notice(stream.until("document.changed"))["id"] == document["id"]

    # Another process, which knows nothing of the stream, confirms and renders them.
    assert work(seeded_database_url, **provider_mock.settings) >= 2
    seen = {(event.name, event.data.get("id")) for event in stream.quiet(2)}
    assert ("booking.changed", booking["id"]) in seen
    assert ("document.changed", document["id"]) in seen
    assert bruno.get(f"/api/trips/{trip['id']}/bookings/{booking['id']}").json()["status"] == (
        "confirmed"
    )
    stream.close()


def test_sharing_a_trip_is_announced_by_the_member_it_names(
    api: Served, sign_in: SignIn, trip: dict[str, Any]
) -> None:
    stream = api.open(BRUNO, trip)
    stream.until("ready")
    alice = sign_in(ALICE)
    shared = alice.post(f"/api/trips/{trip['id']}/members", json={"email": DIEGO, "role": "viewer"})
    assert shared.status_code == 200
    assert _notice(stream.until("member.changed")) == {"id": shared.json()["user"]["id"]}
    stream.close()


def test_a_change_that_is_rolled_back_announces_nothing(
    api: Served, trip: dict[str, Any], seeded_database_url: str
) -> None:
    stream = api.open(CARLA, trip)
    stream.until("ready")
    dsn = make_url(seeded_database_url).set(drivername="postgresql").render_as_string(False)

    async def rolled_back() -> None:
        connection = await asyncpg.connect(dsn)
        try:
            transaction = connection.transaction()
            await transaction.start()
            await connection.execute(
                "UPDATE trips SET name = 'Never saved' WHERE id = $1", uuid.UUID(trip["id"])
            )
            await transaction.rollback()
        finally:
            await connection.close()

    asyncio.run(rolled_back())
    assert [event.name for event in stream.quiet(1)] == []
    run_sql(seeded_database_url, "UPDATE trips SET name = 'Saved' WHERE id = :id", id=trip["id"])
    assert stream.until("trip.changed").data["id"] == trip["id"]
    stream.close()


def test_changes_to_other_trips_are_not_sent(
    api: Served, sign_in: SignIn, trip: dict[str, Any]
) -> None:
    stream = api.open(BRUNO, trip)
    stream.until("ready")
    alice = sign_in(ALICE)
    other = _trip(alice, editors=(BRUNO,))
    _renamed(alice, other, "Elsewhere")
    _added(sign_in(BRUNO), other)
    assert [event.name for event in stream.quiet(1)] == []
    stream.close()


def test_only_participants_can_subscribe(api: Served, trip: dict[str, Any]) -> None:
    assert api.stream(httpx2.Cookies(), trip).status == 401
    assert api.open(DIEGO, trip).status == 404
    viewer = api.open(CARLA, trip)
    assert viewer.status == 200
    viewer.close()


def test_removing_a_participant_ends_their_stream_and_not_the_others(
    api: Served, sign_in: SignIn, trip: dict[str, Any]
) -> None:
    carla, bruno = api.open(CARLA, trip), api.open(BRUNO, trip)
    carla.until("ready")
    bruno.until("ready")
    alice = sign_in(ALICE)
    carla_id = _member_id(alice, trip, CARLA)
    assert alice.delete(f"/api/trips/{trip['id']}/members/{carla_id}").status_code == 204

    carla.until("access_lost")
    assert carla.next() is END
    assert _notice(bruno.until("member.changed")) == {"id": carla_id, "deleted": True}
    _renamed(alice, trip, "Without Carla")
    bruno.until("trip.changed")
    bruno.close()


def test_signing_out_ends_the_stream_by_the_next_heartbeat(
    api: Served, trip: dict[str, Any]
) -> None:
    cookies = api.sign_in(CARLA)
    stream = api.stream(cookies, trip)
    stream.until("ready")
    with httpx2.Client(base_url=api.url, cookies=cookies, headers={CSRF_HEADER: "t"}) as client:
        assert client.post("/api/auth/logout").status_code == 204

    stream.until("access_lost", within=HEARTBEAT * 10)
    assert stream.next() is END


def test_a_lost_listening_connection_makes_streams_resync_and_recovers(
    api: Served, sign_in: SignIn, trip: dict[str, Any], seeded_database_url: str
) -> None:
    stream = api.open(CARLA, trip)
    stream.until("ready")
    terminated = run_sql(
        seeded_database_url,
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = :name",
        name=live.APPLICATION_NAME,
    )
    # Every API process listens, the signed-in clients' included.
    assert terminated
    assert all(row == (True,) for row in terminated)

    # Notices sent while nobody listened are lost; the client is told to refetch.
    stream.until("resync")
    _renamed(sign_in(ALICE), trip, "After the outage")
    stream.until("trip.changed")
    stream.close()


def test_stopping_the_server_ends_open_streams_at_once(api: Served, trip: dict[str, Any]) -> None:
    stream = api.open(CARLA, trip)
    stream.until("ready")
    started = time.monotonic()

    api.server.handle_exit(signal.SIGINT, None)
    api.thread.join(10)

    # The graceful timeout is 30 seconds: the stream did not hold the shutdown.
    assert not api.thread.is_alive()
    assert time.monotonic() - started < 5
    assert stream.until("<end>") is END


def test_a_client_that_falls_behind_gets_one_resync_instead_of_a_backlog() -> None:
    async def scenario() -> list[live.Notice | None]:
        subscription = live.Subscription(2)
        for version in (1, 2, 3):
            subscription.push(live.Notice("item.changed", {"id": "x", "version": version}))
        return [await subscription.next(0.1), await subscription.next(0.1)]

    assert asyncio.run(scenario()) == [live.Notice("resync"), None]


def test_a_malformed_notice_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    hub = live.Hub("postgresql+asyncpg://app:pw@db:5432/app")
    hub._deliver(None, 0, "trip_events", "not json")
    hub._deliver(None, 0, "trip_events", json.dumps({"type": "trip.changed"}))
    assert caplog.text.count("live.bad_notice") == 2
