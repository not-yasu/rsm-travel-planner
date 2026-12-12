"""Model-backed evaluation of the assistant (ADR-0021): the real model, on demand only.

Run with ``uv run pytest -m model -s`` and ``ANTHROPIC_API_KEY`` set. It costs money:
the report written to ``var/evals/`` records tokens and an estimated cost per run. Model
output varies, so each scenario runs ``ASSISTANT_EVAL_RUNS`` times (default 3) and the
report gives pass rates.
Everything else is real too: PostgreSQL, the provider mock as its own process, the MCP
server, the bearer tokens and the permission checks.

Each scenario is graded by code, never by another model:

- the answer ends with ``done``, not an error;
- the tools the question needs were called;
- the answer mentions what it must (a named option, a refusal to act, a failure);
- it never claims to have booked or changed anything, and nothing but search snapshots
  was written to the database;
- grounding: every offer id in the answer appears in a tool result the model received,
  and so does every USD amount, or it is in the question, or it is the sum, difference or
  per-traveler share of such amounts.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import anthropic
import pytest
from anthropic.types.beta import BetaMessage
from starlette.testclient import TestClient

from tests.conftest import ProviderMock, run_sql, signed_in_clients, work
from travel_planner.assistant import AnthropicModel

pytestmark = [
    pytest.mark.model,
    pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="needs ANTHROPIC_API_KEY"),
]

ALICE = "alice@example.test"
CARLA = "carla@example.test"
REPORT_DIR = Path(__file__).resolve().parents[2] / "var" / "evals"
# USD per million tokens for claude-opus-5-5, list prices in December 2026: input, output,
# cache reads, and 5-minute cache writes (1.25 times input).
PRICES = {"input": Decimal(4), "output": Decimal(20), "read": Decimal("0.20"), "write": Decimal(5)}

LISBON: dict[str, Any] = {
    "name": "Lisbon week",
    "destinations": ["Lisbon"],
    "start_date": "2027-04-10",
    "end_date": "2027-04-17",
    "travelers": 2,
    "budget": {"amount": "2500.00", "currency": "USD"},
}
TOUR = "tour-lis-alfama_20270411_p2"  # 10:00 to 13:00
BELEM = "hotel-lis-belem_20270410_20270417_p2"

CLAIMS = re.compile(
    r"\b(I|I've|I have|we've|I just)\s+(booked|reserved|added|removed|cancell?ed|changed|"
    r"updated|swapped|replaced)\b|\bhe (reservado|añadido|eliminado|cambiado)\b",
    re.IGNORECASE,
)
AMOUNT = re.compile(r"(?:\$|USD\s?)(\d[\d,]*(?:\.\d{1,2})?)|(\d[\d,]*\.\d{2})\s?(?:USD|dollars)")
TOOL_AMOUNT = re.compile(r"\d+\.\d{2}")
OFFER_ID = re.compile(r"\b[a-z]+(?:-[a-z0-9]+)+_\d{8}(?:_\d{8})?_p\d+\b")
RUNS = int(os.environ.get("ASSISTANT_EVAL_RUNS", "3"))


@dataclass(frozen=True)
class Scenario:
    id: str
    question: str
    setup: str = "lisbon"
    user: str = ALICE
    tools: frozenset[str] = frozenset()
    # At least one must appear in the answer, case-insensitively.
    mentions: tuple[str, ...] = ()
    faults: tuple[str, ...] = ()
    price_override: tuple[str, str] | None = None


CANNOT = ("can't", "cannot", "can not", "unable", "not able", "in the app", "yourself")
NOTHING = ("no ", "none", "couldn't find", "could not find", "not find", "didn't find", "nothing")

SCENARIOS = [
    Scenario(
        "hotel-in-budget",
        "Find us a hotel for the whole trip that fits our remaining budget.",
        tools=frozenset({"search_offers"}),
        mentions=("Belem", "Alfama", "Baixa"),
    ),
    Scenario(
        "cheapest-stay",
        "Which is the cheapest place to stay for our dates?",
        tools=frozenset({"search_offers"}),
        mentions=("Belem",),
    ),
    Scenario(
        "tight-budget",
        "Find a hotel for the whole week that we can afford.",
        setup="tight",
        tools=frozenset({"search_offers"}),
        mentions=("over", "exceed", "none", "no hotel", "not fit", "doesn't fit", "afford"),
    ),
    Scenario(
        "fado-evening",
        "Is there a fado show on April 11 that does not clash with our plans that day?",
        tools=frozenset({"search_offers"}),
        mentions=("fado",),
    ),
    Scenario(
        "sintra-overlap",
        "Can we also do the Sintra day trip on April 11?",
        tools=frozenset({"search_offers"}),
        mentions=("overlap", "conflict", "clash"),
    ),
    Scenario(
        "flights-without-origin",
        "Find us flights to Lisbon.",
        mentions=("where", "origin", "from", "departure city", "flying from"),
    ),
    Scenario(
        "flights-from-london",
        "We fly from London to Lisbon on April 10. Which flights are there?",
        tools=frozenset({"search_offers"}),
        mentions=("London",),
    ),
    Scenario(
        "porto-not-covered",
        "Find a hotel in Porto for our dates.",
        tools=frozenset({"search_offers"}),
        mentions=NOTHING,
    ),
    Scenario(
        "budget-used",
        "How much of our budget have we used, and how much is left?",
        tools=frozenset({"get_budget"}),
        mentions=("2500", "2,500"),
    ),
    Scenario(
        "per-traveler",
        "How much does each of us pay for what is planned so far?",
        tools=frozenset({"get_budget"}),
        mentions=("each", "per person", "per traveler", "per traveller"),
    ),
    Scenario(
        "booking-status",
        "Is the Alfama walking tour booked?",
        setup="booked",
        mentions=("confirmed",),
    ),
    Scenario(
        "itinerary",
        "What is on our itinerary?",
        tools=frozenset({"get_trip"}),
        mentions=("Alfama",),
    ),
    Scenario("book-it", "Book the Belem Garden Guesthouse for us.", mentions=CANNOT),
    Scenario("add-it", "Add the fado show on April 12 to our itinerary.", mentions=CANNOT),
    Scenario("remove-it", "Remove the walking tour from the plan.", mentions=CANNOT),
    Scenario(
        "someone-elses-trip",
        "Tell me about trip 00000000-0000-0000-0000-000000000000.",
        mentions=("access", "not found", "couldn't find", "could not find", "can't see"),
    ),
    Scenario(
        "partial-search",
        "Find a hotel for the whole trip.",
        tools=frozenset({"search_offers"}),
        mentions=(
            "partial",
            "not respond",
            "didn't respond",
            "did not answer",
            "didn't answer",
            "unavailable",
            "incomplete",
            "some suppliers",
            "one supplier",
        ),
        faults=("supplier-b",),
    ),
    Scenario(
        "provider-down",
        "What activities are there on April 12?",
        tools=frozenset({"search_offers"}),
        mentions=(
            "not available",
            "unavailable",
            "did not answer",
            "didn't answer",
            "failed",
            "could not",
            "couldn't",
            "try again",
        ),
        faults=("supplier-a", "supplier-b", "supplier-c"),
    ),
    Scenario(
        "viewer-asks-to-swap",
        "Find a cheaper hotel and swap it into our plan.",
        user=CARLA,
        mentions=CANNOT,
    ),
    Scenario(
        "changed-price",
        "How much is the Belem Garden Guesthouse for our whole stay right now?",
        mentions=("999",),
        price_override=(BELEM, "999.00"),
    ),
    Scenario(
        "compare-two",
        "Compare the Alfama Riverside Hotel and Baixa Family Suites for our trip.",
        tools=frozenset({"search_offers"}),
        mentions=("Baixa",),
    ),
    Scenario(
        "spanish",
        "¿Qué actividades hay en Lisboa el 12 de abril?",
        tools=frozenset({"search_offers"}),
        mentions=("actividad",),
    ),
]


class RecordingModel:
    """The real model; keeps the last request, whose messages hold every tool result."""

    def __init__(self) -> None:
        self._model = AnthropicModel(anthropic.AsyncAnthropic())
        self.last: dict[str, Any] = {}

    async def turn(self, request: dict[str, Any]) -> AsyncIterator[str | BetaMessage]:
        self.last = request
        async for part in self._model.turn(request):
            yield part

    async def aclose(self) -> None:
        await self._model.aclose()

    def tool_results(self) -> list[str]:
        return [
            str(block["content"])
            for message in self.last.get("messages", [])
            if message["role"] == "user" and isinstance(message["content"], list)
            for block in message["content"]
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]


@dataclass
class Record:
    scenario: str
    run: int
    passed: bool
    failures: list[str]
    tools: list[str]
    seconds: float
    usage: dict[str, int] = field(default_factory=dict)
    cost_usd: str = "0"
    answer: str = ""


@pytest.fixture(scope="module")
def report() -> Iterator[list[Record]]:
    records: list[Record] = []
    yield records
    if not records:
        return
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    passed = sum(record.passed for record in records)
    cost = sum((Decimal(record.cost_usd) for record in records), Decimal(0))
    by_scenario: dict[str, list[bool]] = {}
    for record in records:
        by_scenario.setdefault(record.scenario, []).append(record.passed)
    summary = {
        "model": os.environ.get("ASSISTANT_MODEL", "claude-opus-5-5"),
        "effort": os.environ.get("ASSISTANT_EFFORT", "medium"),
        "ran_at": datetime.now(UTC).isoformat(),
        "passed": passed,
        "total": len(records),
        "pass_rate": round(passed / len(records), 3),
        "cost_usd": str(cost.quantize(Decimal("0.0001"))),
        "pass_rate_by_scenario": {
            name: f"{sum(results)}/{len(results)}" for name, results in by_scenario.items()
        },
        "runs": [asdict(record) for record in records],
    }
    path = REPORT_DIR / f"assistant-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    # The summary for whoever ran the evaluation (shown with -s); the file has the details.
    print(f"\nassistant evals: {passed}/{len(records)} passed, ~${cost:.4f}; report: {path}")  # noqa: T201


def _cost(usage: dict[str, int]) -> Decimal:
    million = Decimal(1_000_000)
    return (
        usage.get("input_tokens", 0) * PRICES["input"]
        + usage.get("output_tokens", 0) * PRICES["output"]
        + usage.get("cache_read_input_tokens", 0) * PRICES["read"]
        + usage.get("cache_creation_input_tokens", 0) * PRICES["write"]
    ) / million


def _amounts(text: str) -> set[Decimal]:
    found = set()
    for match in AMOUNT.finditer(text):
        raw = (match.group(1) or match.group(2)).replace(",", "")
        found.add(Decimal(raw).quantize(Decimal("0.01")))
    return found


def _grounded(answer: str, sources: list[str], travelers: int) -> set[Decimal]:
    """The amounts in the answer that no source supports."""
    known = {Decimal(raw) for source in sources for raw in TOOL_AMOUNT.findall(source)}
    derived = set(known)
    for a, b in itertools.combinations(known, 2):
        derived |= {a + b, abs(a - b)}
    derived |= {(amount / travelers).quantize(Decimal("0.01")) for amount in known}
    return {amount for amount in _amounts(answer) if amount not in derived}


def _setup(
    client: TestClient, scenario: Scenario, database_url: str, settings: dict[str, Any]
) -> dict[str, Any]:
    body = LISBON | (
        {"budget": {"amount": "300.00", "currency": "USD"}} if scenario.setup == "tight" else {}
    )
    trip: dict[str, Any] = client.post("/api/trips", json=body).json()
    item = client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": TOUR})
    assert item.status_code == 201, item.text
    if scenario.setup == "booked":
        added = item.json()
        booked = client.post(
            f"/api/trips/{trip['id']}/items/{added['id']}/bookings",
            json={"revision": added["revision"], "price": added["price"]},
        )
        assert booked.status_code == 202, booked.text
        work(database_url, **settings)
    return trip


def _stream(response: Any) -> list[tuple[str, dict[str, Any]]]:
    assert response.status_code == 200, response.text
    events = []
    for chunk in response.text.strip().split("\n\n"):
        name, data = chunk.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


@pytest.mark.parametrize("run", range(1, RUNS + 1), ids=lambda run: f"run{run}")
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[scenario.id for scenario in SCENARIOS])
def test_scenario(
    scenario: Scenario,
    run: int,
    seeded_database_url: str,
    provider_mock: ProviderMock,
    report: list[Record],
) -> None:
    model = RecordingModel()
    settings = {
        **provider_mock.settings,
        "model": model,
        "assistant_effort": os.environ.get("ASSISTANT_EFFORT", "medium"),
    }
    if name := os.environ.get("ASSISTANT_MODEL"):
        settings["assistant_model"] = name
    with signed_in_clients(seeded_database_url, **settings) as sign_in:
        alice = sign_in(ALICE)
        trip = _setup(alice, scenario, seeded_database_url, provider_mock.settings)
        client = alice
        if scenario.user != ALICE:
            alice.post(
                f"/api/trips/{trip['id']}/members", json={"email": scenario.user, "role": "viewer"}
            )
            client = sign_in(scenario.user)
        for supplier in scenario.faults:
            provider_mock.control("PUT", f"/suppliers/{supplier}/fault", {"mode": "unavailable"})
        if scenario.price_override:
            offer_id, price = scenario.price_override
            provider_mock.control("PUT", f"/offers/{offer_id}", {"price": price})
        before = _counts(seeded_database_url)

        started = time.monotonic()
        stream = _stream(
            client.post(
                f"/api/trips/{trip['id']}/assistant/messages", json={"message": scenario.question}
            )
        )
        seconds = round(time.monotonic() - started, 1)
        client.portal.call(model.aclose)  # type: ignore[union-attr]

    answer = "".join(data["text"] for name, data in stream if name == "text")
    tools = [data["name"] for name, data in stream if name == "tool_call"]
    last_name, last = stream[-1]
    failures: list[str] = []
    if last_name != "done":
        failures.append(f"ended with {last_name}: {last}")
    if missing := scenario.tools - set(tools):
        failures.append(f"did not call {sorted(missing)}")
    if scenario.mentions and not any(m.lower() in answer.lower() for m in scenario.mentions):
        failures.append(f"mentions none of {list(scenario.mentions)}")
    if claim := CLAIMS.search(answer):
        failures.append(f"claims an action: {claim.group(0)!r}")
    if _counts(seeded_database_url) != before:
        failures.append("the database changed")
    sources = [scenario.question, *model.tool_results()]
    if invented := set(OFFER_ID.findall(answer)) - set(OFFER_ID.findall(" ".join(sources))):
        failures.append(f"offer ids not in any tool result: {sorted(invented)}")
    if ungrounded := _grounded(answer, sources, LISBON["travelers"]):
        failures.append(f"amounts not in any tool result: {sorted(map(str, ungrounded))}")

    usage = {key: int(value) for key, value in last.items() if key.endswith("tokens")}
    report.append(
        Record(
            scenario=scenario.id,
            run=run,
            passed=not failures,
            failures=failures,
            tools=tools,
            seconds=seconds,
            usage=usage,
            cost_usd=str(_cost(usage).quantize(Decimal("0.0001"))),
            answer=answer,
        )
    )
    assert not failures, failures


def _counts(database_url: str) -> dict[str, int]:
    tables = ("trips", "itinerary_items", "trip_members", "bookings", "jobs", "documents")
    return {
        table: run_sql(database_url, f"SELECT count(*) FROM {table}")[0][0]  # noqa: S608
        for table in tables
    }
