"""Liveness and readiness: /readyz is ready only when the database and schema are usable."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.testclient import TestClient

from tests.conftest import make_app
from travel_planner import migrations
from travel_planner.migrations import ExpectedSchema


def test_liveness_does_not_depend_on_the_database() -> None:
    with TestClient(make_app()) as client:
        response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_ready_when_the_schema_is_current(client: TestClient) -> None:
    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "checks": {"database": "ok", "migrations": "current"},
    }


def test_not_ready_when_the_database_is_unreachable() -> None:
    with TestClient(make_app()) as client:
        response = client.get("/readyz")

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["checks"] == {"database": "unreachable", "migrations": "unknown"}


def test_not_ready_before_migrations_run(database_url: str) -> None:
    with TestClient(make_app(database_url)) as client:
        response = client.get("/readyz")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "migrations": "pending"}


def test_stays_ready_when_a_newer_release_migrated_the_schema(
    migrated_database_url: str,
) -> None:
    async def stamp_future_revision() -> None:
        engine = create_async_engine(migrated_database_url)
        async with engine.begin() as connection:
            await connection.execute(text("UPDATE alembic_version SET version_num = 'f000'"))
        await engine.dispose()

    asyncio.run(stamp_future_revision())

    with TestClient(make_app(migrated_database_url)) as client:
        response = client.get("/readyz")

    # Expand/contract keeps the previous release compatible during a rolling deploy.
    assert response.status_code == 200
    assert response.json()["checks"] == {"database": "ok", "migrations": "ahead"}


@pytest.mark.parametrize(
    ("current", "status"),
    [
        (frozenset({"0002"}), "current"),
        (frozenset({"0001"}), "pending"),
        (frozenset(), "pending"),
        (frozenset({"0003"}), "ahead"),
    ],
)
def test_schema_status(current: frozenset[str], status: str) -> None:
    expected = ExpectedSchema(heads=frozenset({"0002"}), known=frozenset({"0001", "0002"}))

    assert expected.status(current) == status


def test_expected_schema_matches_the_migration_scripts() -> None:
    expected = migrations.expected_schema()

    assert expected.heads <= expected.known
    assert "0001" in expected.known
