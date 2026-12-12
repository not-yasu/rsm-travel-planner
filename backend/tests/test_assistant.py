"""The assistant (US-11) and its MCP tools (US-12), with a scripted model (ADR-0021).

The scripted model stands in for Claude only: the loop, the MCP client and server, the
bearer tokens, the permission checks, the database and the provider mock are all real.
What the model would say is scripted; everything that happens because of it is not.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import ExitStack
from typing import Any

import anthropic
import httpx2
import pytest
from anthropic.types.beta import BetaMessage
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from starlette.testclient import TestClient

from tests.conftest import ProviderMock, SignIn, make_app, run_sql, signed_in_clients
from travel_planner.access.api import CSRF_HEADER
from travel_planner.assistant import TOOL_NAMES, Tokens
from travel_planner.db import create_engine, session_factory

ALICE = "alice@example.test"
BRUNO = "bruno@example.test"
CARLA = "carla@example.test"
DIEGO = "diego@example.test"

TRIP: dict[str, Any] = {
    "name": "Lisbon week",
    "destinations": ["Lisbon", "Porto"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "travelers": 2,
    "budget": {"amount": "2500.00", "currency": "USD"},
}
BELEM = "hotel-lis-belem_20270410_20270417_p2"
TOUR = "tour-lis-alfama_20270411_p2"

Reply = BetaMessage | Callable[[dict[str, Any]], BetaMessage]
_ids = itertools.count(1)


def text_block(words: str) -> dict[str, Any]:
    return {"type": "text", "text": words, "citations": None}


def call(name: str, **arguments: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": arguments}


def reply(*content: dict[str, Any], stop: str | None = None) -> BetaMessage:
    calls = any(block["type"] == "tool_use" for block in content)
    return BetaMessage.model_validate(
        {
            "id": f"msg_{next(_ids)}",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": list(content),
            "stop_reason": stop or ("tool_use" if calls else "end_turn"),
            "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 50, "cache_read_input_tokens": 800},
        }
    )


class ScriptedModel:
    """Plays its replies in order and keeps every request the loop sent."""

    def __init__(self, *replies: Reply, delay: float = 0, error: Exception | None = None) -> None:
        self._replies = list(replies)
        self._delay = delay
        self._error = error
        self.requests: list[dict[str, Any]] = []

    async def turn(self, request: dict[str, Any]) -> AsyncIterator[str | BetaMessage]:
        # The loop keeps appending to its list of messages: keep them as they were sent.
        self.requests.append({**request, "messages": copy.deepcopy(request["messages"])})
        if self._error is not None:
            raise self._error
        await asyncio.sleep(self._delay)
        scripted = self._replies.pop(0) if len(self._replies) > 1 else self._replies[0]
        message = scripted(request) if callable(scripted) else scripted
        for block in message.content:
            if block.type == "text":
                for word in block.text.split(" "):
                    yield word + " "
        yield message

    def tool_results(self, index: int) -> list[dict[str, Any]]:
        """The tool results the loop sent back in request ``index``."""
        content: list[dict[str, Any]] = self.requests[index]["messages"][-1]["content"]
        return [block for block in content if block["type"] == "tool_result"]


def events(response: httpx2.Response) -> list[tuple[str, dict[str, Any]]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    parsed = []
    for chunk in response.text.strip().split("\n\n"):
        name_line, data_line = chunk.split("\n")
        parsed.append(
            (name_line.removeprefix("event: "), json.loads(data_line.removeprefix("data: ")))
        )
    return parsed


def names(stream: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in stream]


def answer(stream: list[tuple[str, dict[str, Any]]]) -> str:
    return "".join(data["text"] for name, data in stream if name == "text")


def ask(client: TestClient, trip: dict[str, Any], message: str, **body: Any) -> httpx2.Response:
    return client.post(
        f"/api/trips/{trip['id']}/assistant/messages", json={"message": message, **body}
    )


@pytest.fixture
def opened(
    seeded_database_url: str, provider_mock: ProviderMock
) -> Iterator[Callable[..., SignIn]]:
    """``opened(model, **settings)`` signs in clients of an API that uses ``model``."""
    with ExitStack() as stack:

        def open_clients(model: ScriptedModel | None = None, **settings: Any) -> SignIn:
            return stack.enter_context(
                signed_in_clients(
                    seeded_database_url,
                    model=model,
                    **provider_mock.settings,
                    **settings,
                )
            )

        yield open_clients


def _trip_id(request: dict[str, Any]) -> str:
    """The trip the conversation is about, as the loop told the model."""
    context: str = request["messages"][-1]["content"][0]["text"]
    return context.split("trip with id ")[1].split(".")[0]


def create_trip(client: TestClient, **changes: Any) -> dict[str, Any]:
    response = client.post("/api/trips", json=TRIP | changes)
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()
    return created


def share(client: TestClient, trip: dict[str, Any], email: str, role: str) -> None:
    response = client.post(f"/api/trips/{trip['id']}/members", json={"email": email, "role": role})
    assert response.status_code == 200, response.text


def counts(database_url: str) -> dict[str, int]:
    tables = ("trips", "itinerary_items", "trip_members", "bookings", "jobs", "documents")
    return {
        table: run_sql(database_url, f"SELECT count(*) FROM {table}")[0][0]  # noqa: S608
        for table in tables
    }


# --- Answers -----------------------------------------------------------------------------


def test_an_answer_streams_as_it_is_written_and_then_ends(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(reply(text_block("Lisbon in April is mild and sunny.")))
    alice = opened(model)(ALICE)
    trip = create_trip(alice)

    stream = events(ask(alice, trip, "What is the weather like?"))

    assert names(stream)[-1] == "done"
    assert names(stream).count("text") > 1
    assert answer(stream).strip() == "Lisbon in April is mild and sunny."
    assert stream[-1][1]["tool_calls"] == 0


def test_the_model_sees_the_read_only_tools_the_trip_and_the_earlier_turns(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(reply(text_block("Here you go.")))
    alice = opened(model)(ALICE)
    trip = create_trip(alice)
    history = [
        {"role": "user", "text": "Find me a hotel."},
        {"role": "assistant", "text": "Which area do you prefer?"},
    ]

    events(ask(alice, trip, "Near the river.", history=history))

    request = model.requests[0]
    assert {tool["name"] for tool in request["tools"]} == TOOL_NAMES
    messages = request["messages"]
    assert messages[:2] == [
        {"role": "user", "content": "Find me a hotel."},
        {"role": "assistant", "content": "Which area do you prefer?"},
    ]
    latest = [block["text"] for block in messages[2]["content"]]
    assert trip["id"] in latest[0]
    assert latest[1] == "Near the river."


def test_requests_use_the_configured_model_with_caching_thinking_and_fallback(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(reply(text_block("Hi.")))
    alice = opened(model, assistant_effort="high")(ALICE)

    events(ask(alice, create_trip(alice), "Hello"))

    request = model.requests[0]
    assert request["model"] == "claude-opus-5-5"
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"] == {"effort": "high"}
    # The stable prefix (tools and system prompt) and the conversation are both cached.
    assert request["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["fallbacks"] == "default"
    assert "read-only" in request["system"][0]["text"]


# --- Tools through MCP ---------------------------------------------------------------------


def test_tools_run_as_the_user_and_their_results_go_back_to_the_model(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(
        lambda request: reply(call("get_trip", trip_id=_trip_id(request))),
        reply(text_block("Your trip has no items yet.")),
    )
    alice = opened(model)(ALICE)
    trip = create_trip(alice)

    stream = events(ask(alice, trip, "What is planned?"))

    assert names(stream) == ["tool_call", "tool_result", *["text"] * 6, "done"]
    assert stream[0][1]["name"] == "get_trip"
    assert stream[1][1]["ok"] is True
    [result] = model.tool_results(1)
    assert result["is_error"] is False
    details = json.loads(result["content"])
    assert details["trip"]["name"] == "Lisbon week"
    assert details["trip"]["your_role"] == "organizer"
    assert details["remaining_budget_usd"] == "2500.00"


def test_every_tool_answers_in_one_round_and_nothing_is_changed(
    opened: Callable[..., SignIn], seeded_database_url: str
) -> None:
    def all_tools(request: dict[str, Any]) -> BetaMessage:
        trip_id = _trip_id(request)
        return reply(
            call("list_my_trips"),
            call("get_trip", trip_id=trip_id),
            call("get_budget", trip_id=trip_id),
            call("search_offers", trip_id=trip_id, category="accommodation"),
            call("get_offer", trip_id=trip_id, offer_id=BELEM),
            call("get_booking_statuses", trip_id=trip_id),
        )

    model = ScriptedModel(all_tools, reply(text_block("Done.")))
    alice = opened(model)(ALICE)
    trip = create_trip(alice)
    added = alice.post(f"/api/trips/{trip['id']}/items", json={"offer_id": TOUR})
    assert added.status_code == 201, added.text
    before = counts(seeded_database_url)

    stream = events(ask(alice, trip, "Tell me everything."))

    results = model.tool_results(1)
    assert [result["is_error"] for result in results] == [False] * 6
    trips, details, budget, found, offer, statuses = (json.loads(r["content"]) for r in results)
    assert [listed["name"] for listed in trips["trips"]] == ["Lisbon week"]
    assert [item["title"] for item in details["items"]] == [budget["lines"][0]["title"]]
    assert budget["lines"][0]["status"] == "estimate"
    assert BELEM in [candidate["offer"]["offer_id"] for candidate in found["candidates"]]
    assert "Nothing is reserved" in found["note"]
    assert offer["offer_id"] == BELEM
    assert statuses["attempts"] == []
    assert names(stream).count("tool_result") == 6
    # Read-only: the search's snapshot is the only thing stored.
    assert counts(seeded_database_url) == before
    assert run_sql(seeded_database_url, "SELECT count(*) FROM searches")[0][0] == 1


def test_a_trip_id_alone_grants_nothing(
    opened: Callable[..., SignIn], seeded_database_url: str
) -> None:
    other: dict[str, str] = {}
    open_client = opened(
        ScriptedModel(
            lambda _: reply(
                call("get_trip", trip_id=other["id"]),
                call("get_budget", trip_id=other["id"]),
                call("search_offers", trip_id=other["id"], category="accommodation"),
                call("get_offer", trip_id=other["id"], offer_id=BELEM),
                call("get_booking_statuses", trip_id=other["id"]),
            ),
            reply(text_block("I cannot access that trip.")),
        )
    )
    alice, carla = open_client(ALICE), open_client(CARLA)
    shared = create_trip(alice)
    share(alice, shared, CARLA, "viewer")
    other["id"] = create_trip(alice, name="Alice's secret trip")["id"]

    stream = events(ask(carla, shared, "What is in the other trip?"))

    results = [data for name, data in stream if name == "tool_result"]
    assert [result["ok"] for result in results] == [False] * 5
    assert all("trip_not_found" in result["error"] for result in results)
    assert "secret" not in json.dumps(stream)
    # Nothing was searched for a trip Carla cannot see.
    assert run_sql(seeded_database_url, "SELECT count(*) FROM searches")[0][0] == 0


def test_someone_outside_the_trip_cannot_ask_about_it(opened: Callable[..., SignIn]) -> None:
    model = ScriptedModel(reply(text_block("Never sent.")))
    open_client = opened(model)
    trip = create_trip(open_client(ALICE))

    response = ask(open_client(DIEGO), trip, "What is planned?")

    assert response.status_code == 404
    assert response.json()["code"] == "trip_not_found"
    assert model.requests == []


def test_a_viewer_can_use_the_assistant(opened: Callable[..., SignIn]) -> None:
    open_client = opened(ScriptedModel(reply(text_block("Sure."))))
    alice, carla = open_client(ALICE), open_client(CARLA)
    trip = create_trip(alice)
    share(alice, trip, CARLA, "viewer")

    assert names(events(ask(carla, trip, "Hi")))[-1] == "done"


def test_a_tool_the_server_does_not_have_is_an_error_not_an_action(
    opened: Callable[..., SignIn], seeded_database_url: str
) -> None:
    model = ScriptedModel(
        lambda request: reply(call("add_item", trip_id=_trip_id(request), offer_id=BELEM)),
        reply(text_block("I cannot add items; you can add it in the app.")),
    )
    alice = opened(model)(ALICE)
    trip = create_trip(alice)
    before = counts(seeded_database_url)

    stream = events(ask(alice, trip, "Add the Belem hotel."))

    [result] = model.tool_results(1)
    assert result["is_error"] is True
    assert stream[1] == ("tool_result", {**stream[1][1], "ok": False})
    assert counts(seeded_database_url) == before


def test_invalid_tool_arguments_come_back_as_an_error_the_model_can_correct(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(
        lambda request: reply(call("search_offers", trip_id=_trip_id(request), category="cruise")),
        reply(text_block("Let me fix that.")),
    )
    alice = opened(model)(ALICE)

    events(ask(alice, create_trip(alice), "Find a cruise."))

    [result] = model.tool_results(1)
    assert result["is_error"] is True
    assert "category" in result["content"]


def test_a_provider_that_does_not_answer_is_reported_as_a_failed_tool(
    opened: Callable[..., SignIn], provider_mock: ProviderMock
) -> None:
    for supplier in ("supplier-a", "supplier-b"):
        provider_mock.control("PUT", f"/suppliers/{supplier}/fault", {"mode": "unavailable"})
    model = ScriptedModel(
        lambda request: reply(
            call("search_offers", trip_id=_trip_id(request), category="accommodation")
        ),
        reply(text_block("The provider did not answer, so I found nothing.")),
    )
    alice = opened(model)(ALICE)

    stream = events(ask(alice, create_trip(alice), "Find a hotel."))

    [result] = model.tool_results(1)
    assert result["is_error"] is True
    assert "did not answer" in result["content"]
    assert ("tool_result", {**stream[1][1], "ok": False}) == stream[1]
    assert names(stream)[-1] == "done"


def test_the_tools_read_through_connections_that_cannot_write(seeded_database_url: str) -> None:
    async def write() -> None:
        engine = create_engine(seeded_database_url, read_only=True)
        try:
            async with session_factory(engine).begin() as session:
                await session.execute(text("UPDATE users SET display_name = 'changed'"))
        finally:
            await engine.dispose()

    with pytest.raises(DBAPIError, match="read-only transaction"):
        asyncio.run(write())


def test_the_app_gives_the_tools_the_read_only_connections(seeded_database_url: str) -> None:
    with TestClient(make_app(seeded_database_url)) as client:
        sessions = client.app.state.readers.sessions  # type: ignore[attr-defined]

        async def write() -> None:
            async with sessions.begin() as session:
                await session.execute(text("UPDATE users SET display_name = 'changed'"))

        with pytest.raises(DBAPIError, match="read-only transaction"):
            client.portal.call(write)  # type: ignore[union-attr]


# --- Limits and failures -------------------------------------------------------------------


def test_too_many_rounds_of_tools_end_with_an_error_not_an_answer(
    opened: Callable[..., SignIn],
) -> None:
    model = ScriptedModel(reply(call("list_my_trips")))
    alice = opened(model, assistant_max_tool_rounds=2)(ALICE)

    stream = events(ask(alice, create_trip(alice), "Keep looking."))

    assert names(stream)[-1] == "error"
    assert stream[-1][1]["code"] == "too_many_steps"
    assert "done" not in names(stream)
    assert len(model.requests) == 3
    assert names(stream).count("tool_call") == 2


def test_an_answer_that_takes_too_long_is_stopped(opened: Callable[..., SignIn]) -> None:
    model = ScriptedModel(reply(text_block("Too late.")), delay=5)
    alice = opened(model, assistant_timeout_seconds=0.5)(ALICE)

    stream = events(ask(alice, create_trip(alice), "Hello"))

    assert names(stream) == ["error"]
    assert stream[0][1]["code"] == "timeout"


@pytest.mark.parametrize(("stop", "code"), [("refusal", "refused"), ("max_tokens", "incomplete")])
def test_a_refused_or_cut_off_answer_is_not_presented_as_complete(
    opened: Callable[..., SignIn], stop: str, code: str
) -> None:
    model = ScriptedModel(reply(text_block("Partial"), stop=stop))
    alice = opened(model)(ALICE)

    stream = events(ask(alice, create_trip(alice), "Hello"))

    assert names(stream)[-1] == "error"
    assert stream[-1][1]["code"] == code
    assert "done" not in names(stream)


def test_a_model_that_cannot_be_reached_is_reported(opened: Callable[..., SignIn]) -> None:
    unreachable = anthropic.APIConnectionError(
        request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    )
    alice = opened(ScriptedModel(reply(text_block("x")), error=unreachable))(ALICE)

    stream = events(ask(alice, create_trip(alice), "Hello"))

    assert stream == [
        (
            "error",
            {
                "code": "model_unavailable",
                "message": "The AI model could not be reached. Nothing was changed; "
                "try again later.",
            },
        )
    ]


def test_without_an_api_key_the_assistant_is_unavailable(opened: Callable[..., SignIn]) -> None:
    alice = opened()(ALICE)

    response = ask(alice, create_trip(alice), "Hello")

    assert response.status_code == 503
    assert response.json()["code"] == "assistant_not_configured"


@pytest.mark.parametrize(
    "history",
    [
        [{"role": "assistant", "text": "Hi"}, {"role": "user", "text": "Hi"}],
        [{"role": "user", "text": "Hi"}],
        [{"role": "user", "text": "a"}, {"role": "user", "text": "b"}],
    ],
)
def test_the_history_must_alternate_starting_with_the_user(
    opened: Callable[..., SignIn], history: list[dict[str, str]]
) -> None:
    alice = opened(ScriptedModel(reply(text_block("x"))))(ALICE)

    response = ask(alice, create_trip(alice), "Hello", history=history)

    assert response.status_code == 422


# --- The MCP endpoint and its tokens -------------------------------------------------------


def _initialize(client: TestClient, token: str | None) -> httpx2.Response:
    headers = {"Accept": "application/json, text/event-stream"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post(
        "/mcp/",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1"},
            },
        },
    )


@pytest.mark.parametrize(
    "token",
    [None, "not-a-token", Tokens(ttl_seconds=60).issue(uuid.uuid4())],
    ids=["missing", "malformed", "signed-by-another-process"],
)
def test_the_mcp_endpoint_requires_a_token_this_process_issued(
    migrated_database_url: str, token: str | None
) -> None:
    with TestClient(make_app(migrated_database_url)) as client:
        assert _initialize(client, token).status_code == 401


def test_tokens_expire_and_cannot_be_altered() -> None:
    tokens = Tokens(ttl_seconds=60)
    user = uuid.uuid4()
    token = tokens.issue(user, now=1000)

    assert tokens.verify(token, now=1059) == user
    assert tokens.verify(token, now=1060) is None
    version, payload, signature = token.split(".")
    other = Tokens(ttl_seconds=60).issue(uuid.uuid4(), now=1000).split(".")[1]
    assert tokens.verify(f"{version}.{other}.{signature}", now=1000) is None
    assert tokens.verify(f"{version}.{payload}.{signature[:-2]}", now=1000) is None


def test_requests_include_csrf_like_any_other(seeded_database_url: str) -> None:
    """Posting a message changes nothing, but it is under /api like every other call."""
    with TestClient(make_app(seeded_database_url, auth_dev_login=True)) as client:
        client.headers[CSRF_HEADER] = "test"
        assert client.post("/api/auth/dev-login", json={"email": ALICE}).status_code == 200
        del client.headers[CSRF_HEADER]
        response = client.post(
            f"/api/trips/{uuid.uuid4()}/assistant/messages", json={"message": "Hi"}
        )
    assert response.status_code == 403
