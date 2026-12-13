"""A job queue in PostgreSQL: at-least-once, leased, resumed after a crash (ADR-0006).

A job is inserted in the same transaction as the change that needs it, so it exists
exactly when that change does. A worker claims one job at a time under a lease; a job
whose lease ran out belongs to a worker presumed dead and is claimed again. Handlers
therefore may run more than once and must be idempotent.
"""

from __future__ import annotations

import asyncio
import random
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy import ColumnElement, case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner.jobs.models import JobRecord

logger = structlog.get_logger("travel_planner.jobs")

type Sessions = async_sessionmaker[AsyncSession]

# Consecutive crashes or unexpected errors after which a job is parked as failed.
MAX_FAILURES = 8
_BACKOFF_CAP_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class Retry:
    """A handler's ordinary answer "not finished: run me again after this long"."""

    after_seconds: float


type Handler = Callable[[dict[str, Any]], Awaitable[Retry | None]]


@dataclass(frozen=True, slots=True)
class _Claim:
    id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    attempts: int
    failures: int


async def enqueue(
    session: AsyncSession,
    kind: str,
    payload: dict[str, Any],
    *,
    key: str | None = None,
    delay_seconds: float = 0,
) -> None:
    """Add a job in the caller's transaction: it exists if and only if that commits.

    With a ``key``, an unfinished job with the same key is brought forward instead of
    adding a second one; a failed one is queued again.
    """
    run_at = func.now() + _seconds(delay_seconds)
    statement = insert(JobRecord).values(kind=kind, payload=payload, key=key, run_at=run_at)
    if key is not None:
        statement = statement.on_conflict_do_update(
            index_elements=[JobRecord.key],
            set_={
                "run_at": func.least(JobRecord.run_at, statement.excluded.run_at),
                "status": case((JobRecord.status == "failed", "queued"), else_=JobRecord.status),
                "failures": case((JobRecord.status == "failed", 0), else_=JobRecord.failures),
            },
        )
    await session.execute(statement)


def _seconds(seconds: float) -> ColumnElement[object]:
    return func.make_interval(0, 0, 0, 0, 0, 0, seconds)


def backoff_seconds(failures: int) -> float:
    """Exponential, capped, with jitter so retries do not arrive together."""
    return float(min(2.0 ** min(failures, 16), _BACKOFF_CAP_SECONDS) * random.uniform(0.5, 1.0))  # noqa: S311


@dataclass(frozen=True, slots=True)
class Chore:
    """Periodic upkeep a long-running worker does between jobs, such as deleting files
    nothing refers to. It must be safe to run in several workers at once."""

    every_seconds: float
    run: Callable[[], Awaitable[object]]


class Worker:
    def __init__(
        self,
        sessions: Sessions,
        handlers: Mapping[str, Handler],
        *,
        lease_seconds: float = 60,
        poll_seconds: float = 1,
        chores: Sequence[Chore] = (),
    ) -> None:
        self._sessions = sessions
        self._handlers = handlers
        self._chores = chores
        self._lease_seconds = lease_seconds
        self._poll_seconds = poll_seconds

    async def run(self, stop: asyncio.Event) -> None:
        """Work until ``stop`` is set. The job in hand is finished first."""
        logger.info("worker started", kinds=sorted(self._handlers))
        loop = asyncio.get_running_loop()
        due = [loop.time()] * len(self._chores)
        while not stop.is_set():
            for index, chore in enumerate(self._chores):
                if loop.time() >= due[index]:
                    due[index] = loop.time() + chore.every_seconds
                    try:
                        await chore.run()
                    except Exception:
                        logger.exception("worker chore failed")
            try:
                worked = await self.run_once()
            except Exception:
                # The database may be restarting; the queue is still there afterwards.
                logger.exception("worker could not reach the queue")
                worked = False
            if not worked:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self._poll_seconds)
                except TimeoutError:
                    continue
        logger.info("worker stopped")

    async def run_once(self) -> bool:
        """Claim and run one due job. False when none is due."""
        claim = await self._claim()
        if claim is None:
            return False
        log = logger.bind(job_id=str(claim.id), kind=claim.kind, attempt=claim.attempts)
        if claim.failures >= MAX_FAILURES:
            log.error("job parked after repeated failures")
            await self._park(claim)
            return True
        try:
            # Never outlive the lease: after it, another worker may hold the job.
            async with asyncio.timeout(self._lease_seconds * 0.8):
                outcome = await self._handlers[claim.kind](claim.payload)
        except Exception as error:
            log.exception("job failed")
            await self._finish(
                claim,
                status="queued",
                delay_seconds=backoff_seconds(claim.failures + 1),
                failures=claim.failures + 1,
                last_error=f"{type(error).__name__}: {error}"[:2000],
            )
            return True
        if outcome is None:
            await self._done(claim)
        else:
            await self._finish(claim, status="queued", delay_seconds=outcome.after_seconds)
        return True

    async def _claim(self) -> _Claim | None:
        due = (
            select(JobRecord.id)
            .where(
                JobRecord.kind.in_(list(self._handlers)),
                or_(
                    (JobRecord.status == "queued") & (JobRecord.run_at <= func.now()),
                    # Held by a worker that stopped renewing: presumed dead.
                    (JobRecord.status == "running") & (JobRecord.lease_until < func.now()),
                ),
            )
            .order_by(JobRecord.run_at)
            .limit(1)
            # Workers skip rows another worker is claiming instead of queueing behind it.
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        async with self._sessions.begin() as session:
            row = (
                await session.execute(
                    update(JobRecord)
                    .where(JobRecord.id == due)
                    .values(
                        # A job found running was abandoned mid-run: that counts as a failure.
                        failures=JobRecord.failures
                        + case((JobRecord.status == "running", 1), else_=0),
                        status="running",
                        lease_until=func.now() + _seconds(self._lease_seconds),
                        attempts=JobRecord.attempts + 1,
                    )
                    .returning(
                        JobRecord.id,
                        JobRecord.kind,
                        JobRecord.payload,
                        JobRecord.attempts,
                        JobRecord.failures,
                    )
                )
            ).one_or_none()
        return None if row is None else _Claim(*row)

    async def _done(self, claim: _Claim) -> None:
        async with self._sessions.begin() as session:
            # Only the claim that still holds the job may end it.
            await session.execute(
                delete(JobRecord).where(
                    JobRecord.id == claim.id, JobRecord.attempts == claim.attempts
                )
            )

    async def _park(self, claim: _Claim) -> None:
        # Its failure count and last error stay, for whoever looks into it.
        async with self._sessions.begin() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == claim.id, JobRecord.attempts == claim.attempts)
                .values(status="failed", lease_until=None)
            )

    async def _finish(
        self,
        claim: _Claim,
        *,
        status: str,
        delay_seconds: float = 0,
        failures: int = 0,
        last_error: str | None = None,
    ) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(JobRecord)
                .where(JobRecord.id == claim.id, JobRecord.attempts == claim.attempts)
                .values(
                    status=status,
                    run_at=func.now() + _seconds(delay_seconds),
                    lease_until=None,
                    failures=failures,
                    last_error=last_error,
                )
            )
