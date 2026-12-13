"""The job queue against a real PostgreSQL: claims, leases, crashes and retries (ADR-0006)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.conftest import make_jobs_due, run_sql
from travel_planner.jobs import Chore, Retry, Worker, enqueue
from travel_planner.jobs.queue import MAX_FAILURES

type Sessions = async_sessionmaker[AsyncSession]


@asynccontextmanager
async def _sessions(database_url: str) -> AsyncIterator[Sessions]:
    engine = create_async_engine(database_url)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _run[T](database_url: str, work: Callable[[Sessions], Awaitable[T]]) -> T:
    async def run() -> T:
        async with _sessions(database_url) as sessions:
            return await work(sessions)

    return asyncio.run(run())


async def _add(sessions: Sessions, payload: dict[str, Any], **options: Any) -> None:
    async with sessions.begin() as session:
        await enqueue(session, "test", payload, **options)


def _jobs(database_url: str) -> list[Any]:
    return run_sql(
        database_url, "SELECT status, attempts, failures, last_error FROM jobs ORDER BY created_at"
    )


def _expire_leases(database_url: str) -> None:
    run_sql(database_url, "UPDATE jobs SET lease_until = now() - interval '1 second'")


def test_a_job_runs_once_and_is_gone(migrated_database_url: str) -> None:
    seen: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> None:
        seen.append(payload)

    async def scenario(sessions: Sessions) -> list[bool]:
        await _add(sessions, {"n": 1})
        worker = Worker(sessions, {"test": handler})
        return [await worker.run_once(), await worker.run_once()]

    assert _run(migrated_database_url, scenario) == [True, False]
    assert seen == [{"n": 1}]
    assert _jobs(migrated_database_url) == []


def test_a_job_exists_only_if_the_transaction_that_added_it_commits(
    migrated_database_url: str,
) -> None:
    async def change_that_fails(sessions: Sessions) -> None:
        async with sessions.begin() as session:
            await enqueue(session, "test", {})
            raise RuntimeError("the change that needed the job failed")

    async def scenario(sessions: Sessions) -> None:
        with pytest.raises(RuntimeError):
            await change_that_fails(sessions)

    _run(migrated_database_url, scenario)

    assert _jobs(migrated_database_url) == []


def test_workers_racing_for_one_job_run_it_once(migrated_database_url: str) -> None:
    runs = 0

    async def handler(_: dict[str, Any]) -> None:
        nonlocal runs
        runs += 1
        await asyncio.sleep(0.2)

    async def scenario(sessions: Sessions) -> list[bool]:
        await _add(sessions, {})
        workers = [Worker(sessions, {"test": handler}) for _ in range(5)]
        return list(await asyncio.gather(*(worker.run_once() for worker in workers)))

    assert sorted(_run(migrated_database_url, scenario)) == [False] * 4 + [True]
    assert runs == 1


def test_a_job_is_not_run_before_its_time(migrated_database_url: str) -> None:
    async def handler(_: dict[str, Any]) -> None:
        return None

    async def scenario(sessions: Sessions) -> bool:
        await _add(sessions, {}, delay_seconds=3600)
        return await Worker(sessions, {"test": handler}).run_once()

    assert _run(migrated_database_url, scenario) is False
    make_jobs_due(migrated_database_url)
    assert _run(migrated_database_url, lambda s: Worker(s, {"test": handler}).run_once()) is True


def test_a_handler_asking_for_a_retry_is_run_again_later_without_counting_as_a_failure(
    migrated_database_url: str,
) -> None:
    answers: list[Retry | None] = [Retry(600), Retry(600), None]

    async def handler(_: dict[str, Any]) -> Retry | None:
        return answers.pop(0)

    async def once(sessions: Sessions) -> bool:
        return await Worker(sessions, {"test": handler}).run_once()

    _run(migrated_database_url, lambda s: _add(s, {}))
    assert _run(migrated_database_url, once) is True
    # Waiting for its retry time.
    assert _run(migrated_database_url, once) is False
    assert [(row[0], row[2]) for row in _jobs(migrated_database_url)] == [("queued", 0)]

    make_jobs_due(migrated_database_url)
    assert _run(migrated_database_url, once) is True
    make_jobs_due(migrated_database_url)
    assert _run(migrated_database_url, once) is True
    assert _jobs(migrated_database_url) == []


def test_a_job_whose_worker_died_is_taken_over_when_its_lease_runs_out(
    migrated_database_url: str,
) -> None:
    async def dies(_: dict[str, Any]) -> None:
        # The process is killed: nothing after this line runs, not even error handling.
        raise asyncio.CancelledError

    async def crash(sessions: Sessions) -> None:
        await _add(sessions, {"n": 1})
        with pytest.raises(asyncio.CancelledError):
            await Worker(sessions, {"test": dies}).run_once()

    seen: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> None:
        seen.append(payload)

    async def once(sessions: Sessions) -> bool:
        return await Worker(sessions, {"test": handler}).run_once()

    _run(migrated_database_url, crash)
    assert [row[0] for row in _jobs(migrated_database_url)] == ["running"]
    # Still leased to the dead worker: nobody else touches it yet.
    assert _run(migrated_database_url, once) is False

    _expire_leases(migrated_database_url)
    assert _run(migrated_database_url, once) is True
    assert seen == [{"n": 1}]
    assert _jobs(migrated_database_url) == []


def test_a_worker_that_lost_its_lease_cannot_end_the_job_another_worker_now_holds(
    migrated_database_url: str,
) -> None:
    order: list[str] = []
    slow_started, taken_over = asyncio.Event(), asyncio.Event()

    async def slow(_: dict[str, Any]) -> None:
        slow_started.set()
        await taken_over.wait()
        order.append("first worker finishes late")

    async def second(_: dict[str, Any]) -> Retry:
        order.append("second worker runs it")
        return Retry(3600)

    async def scenario(sessions: Sessions) -> None:
        await _add(sessions, {})
        first = asyncio.create_task(Worker(sessions, {"test": slow}).run_once())
        await slow_started.wait()
        async with sessions.begin() as session:
            await session.execute(text("UPDATE jobs SET lease_until = now() - interval '1 second'"))
        assert await Worker(sessions, {"test": second}).run_once() is True
        taken_over.set()
        await first

    _run(migrated_database_url, scenario)

    assert order == ["second worker runs it", "first worker finishes late"]
    # The late finish did not delete the job the second worker rescheduled.
    assert [(row[0], row[1]) for row in _jobs(migrated_database_url)] == [("queued", 2)]


def test_a_failing_job_is_retried_with_backoff_and_parked_after_repeated_failures(
    migrated_database_url: str,
) -> None:
    async def handler(_: dict[str, Any]) -> None:
        raise ValueError("boom")

    async def once(sessions: Sessions) -> bool:
        return await Worker(sessions, {"test": handler}).run_once()

    _run(migrated_database_url, lambda s: _add(s, {}))
    assert _run(migrated_database_url, once) is True
    assert _jobs(migrated_database_url) == [("queued", 1, 1, "ValueError: boom")]
    # Backed off: not due immediately.
    assert _run(migrated_database_url, once) is False

    for _ in range(MAX_FAILURES):
        make_jobs_due(migrated_database_url)
        _run(migrated_database_url, once)

    status, _, failures, error = _jobs(migrated_database_url)[0]
    assert (status, failures, error) == ("failed", MAX_FAILURES, "ValueError: boom")
    make_jobs_due(migrated_database_url)
    assert _run(migrated_database_url, once) is False


def test_adding_a_job_with_the_key_of_a_waiting_one_brings_it_forward_instead_of_duplicating(
    migrated_database_url: str,
) -> None:
    runs = 0

    async def handler(_: dict[str, Any]) -> None:
        nonlocal runs
        runs += 1

    async def scenario(sessions: Sessions) -> list[bool]:
        await _add(sessions, {}, key="booking:1", delay_seconds=3600)
        await _add(sessions, {}, key="booking:1")
        await _add(sessions, {}, key="booking:1", delay_seconds=3600)
        worker = Worker(sessions, {"test": handler})
        return [await worker.run_once(), await worker.run_once()]

    assert _run(migrated_database_url, scenario) == [True, False]
    assert runs == 1


def test_a_running_worker_does_its_chores_between_jobs_and_survives_a_failing_one(
    migrated_database_url: str,
) -> None:
    seen: list[str] = []

    async def handler(_: dict[str, Any]) -> None:
        seen.append("job")

    async def chore() -> None:
        seen.append("chore")

    async def broken() -> None:
        seen.append("broken")
        raise OSError("disk unavailable")

    async def scenario(sessions: Sessions) -> None:
        await _add(sessions, {})
        stop = asyncio.Event()
        worker = Worker(
            sessions,
            {"test": handler},
            poll_seconds=0.05,
            chores=[Chore(3600, broken), Chore(3600, chore)],
        )
        running = asyncio.create_task(worker.run(stop))
        await asyncio.sleep(0.5)
        stop.set()
        await running

    _run(migrated_database_url, scenario)

    # Each chore once (the next is an hour away), the failing one not stopping the rest.
    assert seen == ["broken", "chore", "job"]
