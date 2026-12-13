"""Trip documents: requested without waiting, rendered by the worker (US-09, US-10).

A request freezes what the document shows (its snapshot) and records the document and
its job in one transaction. The worker renders the snapshot and stores the file
completely before the document is marked ``ready`` with the file's checksum. Downloads
check the file against that checksum; a missing or damaged file is generated again
from the same snapshot.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access, bookings, jobs, trips
from travel_planner.access import Action, User
from travel_planner.documents import render, snapshot
from travel_planner.documents.models import ACTIVE, DocumentRecord
from travel_planner.documents.storage import PARTIAL, Storage
from travel_planner.jobs import Retry
from travel_planner.problems import Problem

logger = structlog.get_logger("travel_planner.documents")

type Sessions = async_sessionmaker[AsyncSession]

Status = Literal["waiting", "in_progress", "ready", "failed"]
RENDER = "document.render"


@dataclass(frozen=True, slots=True)
class DocumentView:
    id: uuid.UUID
    trip_id: uuid.UUID
    status: Status
    snapshot_at: datetime
    trip_version: int
    fingerprint: str
    requested_by: User
    sha256: str | None
    size_bytes: int | None
    tries: int
    repairs: int
    failure: str | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None


class FileUnavailableError(Exception):
    """The ready document's file is missing or damaged; it is being generated again."""


def _file(document_id: uuid.UUID) -> str:
    return f"{document_id}.pdf"


def _not_found() -> Problem:
    return Problem(404, "There is no such document in this trip.", code="document_not_found")


class Documents:
    def __init__(
        self,
        sessions: Sessions,
        storage: Storage,
        *,
        max_tries: int = 5,
        retry_base_seconds: float = 5,
        retry_max_seconds: float = 300,
        sweep_grace_seconds: float = 3600,
    ) -> None:
        self._sessions = sessions
        self._storage = storage
        self._max_tries = max_tries
        self._retry_base = retry_base_seconds
        self._retry_max = retry_max_seconds
        self._grace = timedelta(seconds=sweep_grace_seconds)

    def handlers(self) -> dict[str, jobs.Handler]:
        async def render_one(payload: dict[str, Any]) -> Retry | None:
            return await self.render(uuid.UUID(payload["document_id"]))

        return {RENDER: render_one}

    def chores(self) -> list[jobs.Chore]:
        """Deleting unreferenced files, as often as the grace period they are kept for."""
        return [jobs.Chore(self._grace.total_seconds(), self.sweep)]

    # --- Requests from people ---------------------------------------------------------

    async def request(self, user: User, trip_id: uuid.UUID) -> tuple[DocumentView, bool]:
        """Freeze the trip as it is now and have its document rendered.

        Returns the document and whether this call created it: while a document with the
        same content is still being generated, asking again returns it.
        """
        async with self._sessions() as session:
            # Trip, items and bookings as of one moment.
            await bookings.consistent_reads(session)
            await access.authorize(session, user, trip_id, Action.GENERATE_DOCUMENTS)
            plan = await trips.plan(session, trip_id)
            budget = await bookings.budget_in(session, plan)
            attempts = await bookings.attempts_in(session, trip_id)
            frozen = snapshot.build(plan, budget, attempts, budget.as_of)
        fingerprint = snapshot.fingerprint(frozen)

        async with self._sessions.begin() as session:
            await access.authorize(session, user, trip_id, Action.GENERATE_DOCUMENTS)
            document_id = await session.scalar(
                insert(DocumentRecord)
                .values(
                    id=uuid.uuid4(),
                    trip_id=trip_id,
                    snapshot=frozen,
                    snapshot_at=datetime.fromisoformat(frozen["taken_at"]),
                    fingerprint=fingerprint,
                    request_key=fingerprint,
                    trip_version=plan.version,
                    requested_by=user.id,
                )
                .on_conflict_do_nothing(index_elements=["trip_id", "request_key"])
                .returning(DocumentRecord.id)
            )
            if document_id is None:
                existing = await session.scalar(
                    select(DocumentRecord).where(
                        DocumentRecord.trip_id == trip_id,
                        DocumentRecord.request_key == fingerprint,
                    )
                )
                if existing is not None:
                    return await self._view(session, existing), False
                raise Problem(409, "Ask again.", code="document_request_conflict")
            # In the same transaction: the job exists if and only if the document does.
            await jobs.enqueue(
                session, RENDER, {"document_id": str(document_id)}, key=f"document:{document_id}"
            )
            record = await session.get_one(DocumentRecord, document_id)
            return await self._view(session, record), True

    async def list_for_trip(self, user: User, trip_id: uuid.UUID) -> list[DocumentView]:
        """Every document of the trip, newest first."""
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.DOWNLOAD_DOCUMENTS)
            records = list(
                await session.scalars(
                    select(DocumentRecord)
                    .where(DocumentRecord.trip_id == trip_id)
                    .order_by(DocumentRecord.created_at.desc(), DocumentRecord.id)
                )
            )
            return await self._views(session, records)

    async def get(self, user: User, trip_id: uuid.UUID, document_id: uuid.UUID) -> DocumentView:
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.DOWNLOAD_DOCUMENTS)
            return await self._view(session, await self._find(session, trip_id, document_id))

    async def retry(self, user: User, trip_id: uuid.UUID, document_id: uuid.UUID) -> DocumentView:
        """Render a failed document again, from the same snapshot."""
        async with self._sessions.begin() as session:
            await access.authorize(session, user, trip_id, Action.GENERATE_DOCUMENTS)
            record = await self._find(session, trip_id, document_id, lock=True)
            if record.status != "failed":
                raise Problem(
                    409,
                    f"Only a failed document can be retried; this one is {record.status}.",
                    code="document_not_failed",
                    extra={"status": record.status},
                )
            record.status = "waiting"
            record.tries = 0
            record.failure = None
            record.last_error = None
            record.updated_at = func.now()
            await jobs.enqueue(
                session, RENDER, {"document_id": str(record.id)}, key=f"document:{record.id}"
            )
            await session.flush()
            await session.refresh(record)
            return await self._view(session, record)

    async def download(
        self, user: User, trip_id: uuid.UUID, document_id: uuid.UUID
    ) -> tuple[DocumentView, bytes]:
        """The ready document's file, checked against the checksum recorded for it.

        Raises ``FileUnavailableError`` if the file is missing or damaged, after having
        the document generated again from its snapshot.
        """
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.DOWNLOAD_DOCUMENTS)
            view = await self._view(session, await self._find(session, trip_id, document_id))
        if view.status != "ready" or view.sha256 is None:
            raise Problem(
                409,
                f"The document is not ready: it is {view.status.replace('_', ' ')}.",
                code="document_not_ready",
                extra={"status": view.status},
            )
        data = await self._storage.read(_file(document_id))
        if data is not None and hashlib.sha256(data).hexdigest() == view.sha256:
            return view, data
        await self._repair(document_id, view.sha256, missing=data is None)
        raise FileUnavailableError

    async def _repair(self, document_id: uuid.UUID, sha256: str, *, missing: bool) -> None:
        problem = "missing" if missing else "damaged (its checksum does not match)"
        async with self._sessions.begin() as session:
            # Only the first reader to notice starts a repair.
            repaired = await session.scalar(
                update(DocumentRecord)
                .where(
                    DocumentRecord.id == document_id,
                    DocumentRecord.status == "ready",
                    DocumentRecord.sha256 == sha256,
                )
                .values(
                    status="in_progress",
                    tries=0,
                    repairs=DocumentRecord.repairs + 1,
                    last_error=f"The stored file was {problem}.",
                    updated_at=func.now(),
                )
                .returning(DocumentRecord.id)
            )
            if repaired is not None:
                await jobs.enqueue(
                    session,
                    RENDER,
                    {"document_id": str(document_id)},
                    key=f"document:{document_id}",
                )
                logger.error("document file %s", problem, document_id=str(document_id))

    # --- The worker -------------------------------------------------------------------

    async def render(self, document_id: uuid.UUID) -> Retry | None:
        """Render and store the document. Safe to run any number of times."""
        async with self._sessions.begin() as session:
            record = await session.get(DocumentRecord, document_id, with_for_update=True)
            if record is None or record.status not in ACTIVE:
                return None
            record.status = "in_progress"
            record.tries += 1
            record.updated_at = func.now()
            tries, expected, frozen = record.tries, record.sha256, record.snapshot

        try:
            data = render.render(str(document_id), frozen)
        except Exception as error:  # The same snapshot would fail again: no automatic retry.
            logger.exception("document could not be rendered", document_id=str(document_id))
            await self._fail(document_id, f"The document could not be rendered: {error}")
            return None

        try:
            await self._storage.write(_file(document_id), data)
        except OSError as error:
            return await self._not_stored(document_id, tries, error)

        sha256 = hashlib.sha256(data).hexdigest()
        if expected is not None and expected != sha256:
            # Deterministic rendering makes this unexpected: say so, keep the new file.
            logger.warning(
                "regenerated document differs from the original",
                document_id=str(document_id),
                expected=expected,
                actual=sha256,
            )
        async with self._sessions.begin() as session:
            # Recorded only now that the whole file is in place.
            await session.execute(
                update(DocumentRecord)
                .where(DocumentRecord.id == document_id, DocumentRecord.status == "in_progress")
                .values(
                    status="ready",
                    sha256=sha256,
                    size_bytes=len(data),
                    request_key=None,
                    last_error=None,
                    failure=None,
                    ready_at=func.now(),
                    updated_at=func.now(),
                )
            )
        return None

    async def _not_stored(self, document_id: uuid.UUID, tries: int, error: OSError) -> Retry | None:
        message = f"The file could not be stored: {error.strerror or error}"
        logger.warning(
            "document file could not be stored", document_id=str(document_id), tries=tries
        )
        if tries >= self._max_tries:
            await self._fail(document_id, f"{message} (after {tries} attempts).")
            return None
        async with self._sessions.begin() as session:
            await session.execute(
                update(DocumentRecord)
                .where(DocumentRecord.id == document_id)
                .values(last_error=message, updated_at=func.now())
            )
        return Retry(min(self._retry_base * 2 ** (tries - 1), self._retry_max))

    async def _fail(self, document_id: uuid.UUID, cause: str) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(DocumentRecord)
                .where(DocumentRecord.id == document_id, DocumentRecord.status.in_(ACTIVE))
                .values(
                    status="failed",
                    failure=cause,
                    request_key=None,
                    updated_at=func.now(),
                )
            )

    async def sweep(self) -> list[str]:
        """Delete files no document refers to: partial writes and orphans of a crash.

        Only files older than the grace period go, so a file being written now, or one
        whose document is about to be recorded, is left alone. Returns what it deleted.
        """
        async with self._sessions() as session:
            now: datetime = (await session.execute(select(func.now()))).scalar_one()
            kept = {
                _file(document_id)
                for document_id in await session.scalars(
                    select(DocumentRecord.id).where(DocumentRecord.status != "failed")
                )
            }
        deleted = []
        for stored in await self._storage.files():
            if now - stored.modified_at < self._grace:
                continue
            if stored.name.endswith(PARTIAL) or stored.name not in kept:
                await self._storage.delete(stored.name)
                deleted.append(stored.name)
        if deleted:
            logger.info("deleted unreferenced document files", files=deleted)
        return deleted

    # --- Reading ----------------------------------------------------------------------

    async def _find(
        self,
        session: AsyncSession,
        trip_id: uuid.UUID,
        document_id: uuid.UUID,
        *,
        lock: bool = False,
    ) -> DocumentRecord:
        statement = select(DocumentRecord).where(
            DocumentRecord.id == document_id, DocumentRecord.trip_id == trip_id
        )
        if lock:
            statement = statement.with_for_update()
        record = await session.scalar(statement)
        if record is None:
            raise _not_found()
        return record

    async def _view(self, session: AsyncSession, record: DocumentRecord) -> DocumentView:
        return (await self._views(session, [record]))[0]

    async def _views(
        self, session: AsyncSession, records: list[DocumentRecord]
    ) -> list[DocumentView]:
        users = await access.users_by_id(session, (record.requested_by for record in records))
        return [
            DocumentView(
                id=record.id,
                trip_id=record.trip_id,
                status=record.status,  # type: ignore[arg-type]
                snapshot_at=record.snapshot_at,
                trip_version=record.trip_version,
                fingerprint=record.fingerprint,
                requested_by=users[record.requested_by],
                sha256=record.sha256,
                size_bytes=record.size_bytes,
                tries=record.tries,
                repairs=record.repairs,
                failure=record.failure,
                last_error=record.last_error,
                created_at=record.created_at,
                updated_at=record.updated_at,
                ready_at=record.ready_at,
            )
            for record in records
        ]
