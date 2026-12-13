"""Trip documents (US-09, US-10): frozen snapshots, files written whole, damage repaired.

The API and the worker run as separate processes would, sharing a documents directory
and the database. Bookings go through the provider mock as its own process.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import pytest
from httpx2 import Response
from pypdf import PdfReader
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.testclient import TestClient

from tests.conftest import ProviderMock, SignIn, make_jobs_due, run_sql, signed_in_clients, work
from travel_planner.documents import Documents, LocalStorage
from travel_planner.documents.render import render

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
TOUR = "tour-lis-alfama_20270411_p2"  # 70.00
FADO = "show-lis-fado_20270411_p2"  # 130.00
SINTRA = "trip-lis-sintra_20270411_p2"  # 158.00


class Work(Protocol):
    def __call__(self, *, now: bool = False, **settings: Any) -> int:
        """Run every due job and return how many ran; ``now`` skips the wait for retries."""
        ...


@pytest.fixture
def documents_dir(tmp_path: Path) -> Path:
    return tmp_path / "documents"


@pytest.fixture
def settings(provider_mock: ProviderMock, documents_dir: Path) -> dict[str, Any]:
    return {**provider_mock.settings, "documents_dir": documents_dir}


@pytest.fixture
def sign_in(seeded_database_url: str, settings: dict[str, Any]) -> Iterator[SignIn]:
    with signed_in_clients(seeded_database_url, **settings) as open_client:
        yield open_client


@pytest.fixture
def run_worker(seeded_database_url: str, settings: dict[str, Any]) -> Work:
    def run(*, now: bool = False, **overrides: Any) -> int:
        if now:
            make_jobs_due(seeded_database_url)
        return work(seeded_database_url, **(settings | overrides))

    return run


@pytest.fixture
def trip(sign_in: SignIn) -> dict[str, Any]:
    """Alice's trip, with Bruno as editor and Carla as viewer."""
    alice = sign_in(ALICE)
    created: dict[str, Any] = alice.post("/api/trips", json=TRIP).json()
    for email, role in ((BRUNO, "editor"), (CARLA, "viewer")):
        shared = alice.post(
            f"/api/trips/{created['id']}/members", json={"email": email, "role": role}
        )
        assert shared.status_code == 200
    return created


@pytest.fixture
def bruno(sign_in: SignIn) -> TestClient:
    return sign_in(BRUNO)


def _added(client: TestClient, trip: dict[str, Any], offer_id: str) -> dict[str, Any]:
    response = client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": offer_id})
    assert response.status_code == 201, response.text
    item: dict[str, Any] = response.json()
    return item


def _booked(client: TestClient, trip: dict[str, Any], item: dict[str, Any]) -> None:
    response = client.post(
        f"/api/trips/{trip['id']}/items/{item['id']}/bookings",
        json={"revision": item["revision"], "price": item["price"]},
    )
    assert response.status_code == 202, response.text


def _requested(client: TestClient, trip: dict[str, Any]) -> dict[str, Any]:
    response = client.post(f"/api/trips/{trip['id']}/documents")
    assert response.status_code == 202, response.text
    document: dict[str, Any] = response.json()
    return document


def _document(client: TestClient, document: dict[str, Any]) -> dict[str, Any]:
    response = client.get(f"/api/trips/{document['trip_id']}/documents/{document['id']}")
    assert response.status_code == 200, response.text
    current: dict[str, Any] = response.json()
    return current


def _download(client: TestClient, document: dict[str, Any]) -> Response:
    return client.get(f"/api/trips/{document['trip_id']}/documents/{document['id']}/file")


def _text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def _stored(documents_dir: Path, document: dict[str, Any]) -> Path:
    return documents_dir / f"{document['id']}.pdf"


# --- US-09: generated without waiting, with a visible status ----------------------------


def test_a_document_is_generated_in_the_background_and_shows_the_trip(
    bruno: TestClient,
    sign_in: SignIn,
    trip: dict[str, Any],
    run_worker: Work,
    documents_dir: Path,
) -> None:
    tour = _added(bruno, trip, TOUR)
    _added(bruno, trip, FADO)
    _booked(bruno, trip, tour)
    run_worker()

    response = bruno.post(f"/api/trips/{trip['id']}/documents")

    assert response.status_code == 202
    document = response.json()
    assert response.headers["Location"] == f"/api/trips/{trip['id']}/documents/{document['id']}"
    assert (document["status"], document["download_url"]) == ("waiting", None)
    assert document["trip_version"] == trip["version"]
    assert document["requested_by"]["display_name"].startswith("Bruno")
    # Nothing is offered before the file exists.
    assert not _stored(documents_dir, document).exists()
    not_ready = _download(bruno, document)
    assert (not_ready.status_code, not_ready.json()["code"]) == (409, "document_not_ready")

    assert run_worker() == 1

    ready = _document(sign_in(CARLA), document)
    assert ready["status"] == "ready"
    assert ready["download_url"] == f"/api/trips/{trip['id']}/documents/{document['id']}/file"
    downloaded = _download(sign_in(CARLA), document)
    assert downloaded.status_code == 200
    assert downloaded.headers["Content-Type"] == "application/pdf"
    assert "attachment" in downloaded.headers["Content-Disposition"]
    pdf = downloaded.content
    assert pdf.startswith(b"%PDF-")
    assert hashlib.sha256(pdf).hexdigest() == ready["sha256"]
    assert len(pdf) == ready["size_bytes"]
    assert downloaded.headers["ETag"] == f'"{ready["sha256"]}"'

    text = _text(pdf)
    for expected in (
        "Lisbon week",
        f"trip version {trip['version']}",
        ready["fingerprint"],
        "Alfama and tram 28 walking tour",
        "Fado dinner show",
        "70.00 USD | Confirmed",
        "130.00 USD | Estimate",
        "Confirmed: 70.00 USD",
        "Estimates: 130.00 USD",
        "Total: 200.00 USD",
        "Remaining budget: 2300.00 USD",
        "(attempt 1): confirmed",
        f"Document {document['id']}",
    ):
        assert expected in " ".join(text.split()), expected


def test_asking_again_while_it_is_generated_returns_the_same_document(
    sign_in: SignIn,
    bruno: TestClient,
    trip: dict[str, Any],
    run_worker: Work,
    seeded_database_url: str,
) -> None:
    _added(bruno, trip, TOUR)
    clients = [sign_in(BRUNO if number % 2 else ALICE) for number in range(6)]
    start = threading.Barrier(len(clients))

    def ask(client: TestClient) -> Response:
        start.wait()
        return client.post(f"/api/trips/{trip['id']}/documents")

    with ThreadPoolExecutor(len(clients)) as pool:
        responses = list(pool.map(ask, clients))

    assert sorted(response.status_code for response in responses) == [200] * 5 + [202]
    assert len({response.json()["id"] for response in responses}) == 1
    assert run_sql(seeded_database_url, "SELECT count(*) FROM jobs")[0][0] == 1
    assert run_worker() == 1

    # Once it is ready, asking again is a new document of a new moment, even if the same.
    again = _requested(bruno, trip)
    first = responses[0].json()
    assert again["id"] != first["id"]
    assert again["fingerprint"] == first["fingerprint"]


def test_the_list_restores_each_documents_state_after_a_reload(
    bruno: TestClient, sign_in: SignIn, trip: dict[str, Any], run_worker: Work
) -> None:
    first = _requested(bruno, trip)
    run_worker()
    _added(bruno, trip, TOUR)
    second = _requested(bruno, trip)

    # Another browser, another API process.
    listed = sign_in(CARLA).get(f"/api/trips/{trip['id']}/documents").json()

    assert [(document["id"], document["status"]) for document in listed] == [
        (second["id"], "waiting"),
        (first["id"], "ready"),
    ]


# --- US-10: what a document represents never changes -------------------------------------


def test_later_edits_do_not_change_an_existing_document(
    bruno: TestClient,
    trip: dict[str, Any],
    run_worker: Work,
    provider_mock: ProviderMock,
) -> None:
    tour = _added(bruno, trip, TOUR)
    document = _requested(bruno, trip)
    # Edits after the request, before the worker renders it.
    _added(bruno, trip, SINTRA)
    bruno.delete(
        f"/api/trips/{trip['id']}/items/{tour['id']}",
        headers={"If-Match": f'"{tour["version"]}"'},
    )
    provider_mock.control("PUT", f"/offers/{TOUR}", {"price": "500.00"})
    run_worker()

    text = " ".join(_text(_download(bruno, document).content).split())

    assert "Alfama and tram 28 walking tour" in text
    assert "Total: 70.00 USD" in text
    assert "Sintra" not in text
    assert " 500.00 USD" not in text

    # A new document shows the trip as it is now.
    newer = _requested(bruno, trip)
    run_worker()
    assert newer["fingerprint"] != document["fingerprint"]
    newer_text = " ".join(_text(_download(bruno, newer).content).split())
    assert "Sintra day trip" in newer_text
    assert "Alfama" not in newer_text


def test_rendering_is_deterministic_so_a_lost_file_can_be_checked_against_the_original(
    bruno: TestClient, trip: dict[str, Any], run_worker: Work, seeded_database_url: str
) -> None:
    _added(bruno, trip, TOUR)
    document = _requested(bruno, trip)
    run_worker()
    stored = run_sql(
        seeded_database_url,
        "SELECT snapshot, sha256 FROM documents WHERE id = :id",
        id=document["id"],
    )[0]

    # In another process, at another time.
    time.sleep(1.1)
    again = render(document["id"], stored[0])

    assert hashlib.sha256(again).hexdigest() == stored[1]


def test_text_the_pdf_font_lacks_is_shown_instead_of_breaking_the_document() -> None:
    snapshot = {
        "taken_at": "2027-04-01T10:00:00+00:00",
        "trip": {
            "id": "t",
            "name": "Café — “best” trip 旅",
            "destinations": ["Lisbon"],
            "start_date": "2027-04-10",
            "end_date": "2027-04-17",
            "travelers": 2,
            "budget": "100.00",
            "version": 1,
        },
        "items": [],
        "totals": {
            "confirmed": "0.00",
            "in_progress": "0.00",
            "estimated": "0.00",
            "total": "0.00",
            "remaining": "100.00",
            "over_budget_by": None,
            "used_percent": "0.00",
            "per_traveler": ["0.00", "0.00"],
        },
        "bookings": [],
        "rules": [],
    }

    text = _text(render("d", snapshot))

    assert 'Café - "best" trip ?' in text
    assert "The itinerary is empty." in text


# --- Interruptions and damaged files ------------------------------------------------------


def test_a_worker_killed_while_writing_leaves_nothing_presented_as_ready(
    bruno: TestClient,
    trip: dict[str, Any],
    run_worker: Work,
    seeded_database_url: str,
    documents_dir: Path,
) -> None:
    _added(bruno, trip, TOUR)
    document = _requested(bruno, trip)
    # What a worker killed halfway through writing leaves: its claim, the document in
    # progress and a partial file under its temporary name.
    run_sql(
        seeded_database_url,
        "UPDATE jobs SET status = 'running', attempts = 1, "
        "lease_until = now() + interval '1 minute'",
    )
    run_sql(
        seeded_database_url,
        "UPDATE documents SET status = 'in_progress', tries = 1 WHERE id = :id",
        id=document["id"],
    )
    documents_dir.mkdir(parents=True)
    partial = documents_dir / f"{document['id']}.pdf.part"
    partial.write_bytes(b"%PDF-1.3 truncated")

    assert _document(bruno, document)["status"] == "in_progress"
    assert _download(bruno, document).status_code == 409
    assert run_worker() == 0

    run_sql(seeded_database_url, "UPDATE jobs SET lease_until = now() - interval '1 second'")
    assert run_worker() == 1

    ready = _document(bruno, document)
    assert ready["status"] == "ready"
    pdf = _download(bruno, document).content
    assert hashlib.sha256(pdf).hexdigest() == ready["sha256"]


def test_a_file_that_cannot_be_stored_fails_after_its_tries_and_can_be_retried(
    bruno: TestClient,
    sign_in: SignIn,
    trip: dict[str, Any],
    run_worker: Work,
    tmp_path: Path,
) -> None:
    _added(bruno, trip, TOUR)
    document = _requested(bruno, trip)
    # Storage that refuses every write: its directory is a file.
    broken = tmp_path / "not-a-directory"
    broken.write_text("")

    assert run_worker(documents_dir=broken, document_max_tries=2) == 1
    trying = _document(bruno, document)
    assert (trying["status"], trying["failure"]) == ("in_progress", None)
    assert trying["last_error"].startswith("The file could not be stored")
    assert run_worker(now=True, documents_dir=broken, document_max_tries=2) == 1

    failed = _document(bruno, document)
    assert failed["status"] == "failed"
    assert "after 2 attempts" in failed["failure"]
    assert failed["download_url"] is None
    assert _download(bruno, document).status_code == 409
    # A failed document is not retried on its own.
    assert run_worker(now=True) == 0
    # Viewers cannot retry it.
    carla_retry = sign_in(CARLA).post(f"/api/trips/{trip['id']}/documents/{document['id']}/retry")
    assert carla_retry.status_code == 403

    retried = bruno.post(f"/api/trips/{trip['id']}/documents/{document['id']}/retry")

    assert retried.status_code == 202
    assert (retried.json()["status"], retried.json()["failure"]) == ("waiting", None)
    assert run_worker() == 1
    ready = _document(bruno, document)
    assert ready["status"] == "ready"
    # The same document, of the same moment.
    assert (ready["id"], ready["snapshot_at"], ready["fingerprint"]) == (
        document["id"],
        document["snapshot_at"],
        document["fingerprint"],
    )
    again = bruno.post(f"/api/trips/{trip['id']}/documents/{document['id']}/retry")
    assert (again.status_code, again.json()["code"]) == (409, "document_not_failed")


@pytest.mark.parametrize("damage", ["deleted", "truncated", "replaced"])
def test_a_missing_or_damaged_file_is_never_served_and_is_regenerated_from_its_snapshot(
    bruno: TestClient,
    trip: dict[str, Any],
    run_worker: Work,
    documents_dir: Path,
    damage: str,
) -> None:
    _added(bruno, trip, TOUR)
    document = _requested(bruno, trip)
    run_worker()
    original = _download(bruno, document).content
    stored = _stored(documents_dir, document)
    if damage == "deleted":
        stored.unlink()
    elif damage == "truncated":
        stored.write_bytes(original[: len(original) // 2])
    else:
        stored.write_bytes(original.replace(b"Lisbon week", b"Paris weeks"))

    refused = _download(bruno, document)

    assert refused.status_code == 503
    assert refused.json()["code"] == "document_unavailable"
    assert refused.headers["Retry-After"] == "5"
    repairing = _document(bruno, document)
    assert (repairing["status"], repairing["repairs"]) == ("in_progress", 1)
    assert "missing or damaged" in repairing["explanation"]
    assert repairing["download_url"] is None
    # A second reader does not start a second repair.
    assert _download(bruno, document).status_code == 409

    assert run_worker() == 1

    repaired = _download(bruno, document)
    assert repaired.status_code == 200
    # Generated again from the same snapshot: byte for byte the original.
    assert repaired.content == original
    assert _document(bruno, document)["repairs"] == 1


def test_unreferenced_files_are_swept_after_a_grace_period(
    bruno: TestClient,
    trip: dict[str, Any],
    run_worker: Work,
    seeded_database_url: str,
    documents_dir: Path,
) -> None:
    _added(bruno, trip, TOUR)
    ready = _requested(bruno, trip)
    run_worker()
    orphan = documents_dir / "00000000-0000-4000-8000-000000000000.pdf"
    partial = documents_dir / f"{ready['id']}.pdf.part"
    recent = documents_dir / "00000000-0000-4000-8000-000000000001.pdf"
    for path in (orphan, partial, recent):
        path.write_bytes(b"left behind")
    an_hour_ago = datetime.now(UTC).timestamp() - 3700
    for path in (orphan, partial, _stored(documents_dir, ready)):
        os.utime(path, (an_hour_ago, an_hour_ago))

    async def sweep() -> list[str]:
        engine = create_async_engine(seeded_database_url)
        try:
            documents = Documents(async_sessionmaker(engine), LocalStorage(documents_dir))
            return await documents.sweep()
        finally:
            await engine.dispose()

    deleted = asyncio.run(sweep())

    assert sorted(deleted) == sorted([orphan.name, partial.name])
    # The ready document's file stays, and so does a file that may be being recorded now.
    assert _stored(documents_dir, ready).exists()
    assert recent.exists()
    assert _download(bruno, ready).status_code == 200


# --- Permissions --------------------------------------------------------------------------


def test_viewers_download_documents_and_cannot_generate_them(
    sign_in: SignIn, bruno: TestClient, trip: dict[str, Any], run_worker: Work
) -> None:
    carla = sign_in(CARLA)

    refused = carla.post(f"/api/trips/{trip['id']}/documents")

    assert (refused.status_code, refused.json()["code"]) == (403, "role_not_allowed")
    document = _requested(bruno, trip)
    run_worker()
    assert _download(carla, document).status_code == 200


def test_people_outside_the_trip_cannot_see_or_download_its_documents(
    sign_in: SignIn, bruno: TestClient, trip: dict[str, Any], run_worker: Work
) -> None:
    document = _requested(bruno, trip)
    run_worker()
    diego = sign_in(DIEGO)
    own_trip = diego.post("/api/trips", json=TRIP).json()

    for response in (
        diego.post(f"/api/trips/{trip['id']}/documents"),
        diego.get(f"/api/trips/{trip['id']}/documents"),
        _document_response(diego, trip["id"], document["id"]),
        diego.get(f"/api/trips/{trip['id']}/documents/{document['id']}/file"),
        diego.post(f"/api/trips/{trip['id']}/documents/{document['id']}/retry"),
    ):
        assert (response.status_code, response.json()["code"]) == (404, "trip_not_found")

    # Not through a trip of their own either.
    through_own = diego.get(f"/api/trips/{own_trip['id']}/documents/{document['id']}/file")
    assert (through_own.status_code, through_own.json()["code"]) == (404, "document_not_found")


def _document_response(client: TestClient, trip_id: str, document_id: str) -> Response:
    return client.get(f"/api/trips/{trip_id}/documents/{document_id}")
