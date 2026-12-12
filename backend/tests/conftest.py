"""Fixtures: a real PostgreSQL with a fresh database per test (ADR-0022).

PostgreSQL runs in testcontainers. Where Docker is not available, TEST_POSTGRES_URL points
the tests at an existing server instead, as a user allowed to create databases.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from travel_planner import access, migrations
from travel_planner.app import create_app
from travel_planner.config import Settings
from travel_planner.observability import configure_logging

POSTGRES_IMAGE = "postgres:18.7-alpine"
# Nothing listens on port 1: connections are refused immediately.
UNREACHABLE_DATABASE_URL = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


@pytest.fixture(scope="session", autouse=True)
def _logging() -> None:
    configure_logging("INFO", "json")


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """URL of the PostgreSQL server's default database, for creating test databases."""
    external = os.environ.get("TEST_POSTGRES_URL")
    if external:
        yield external
        return
    with PostgresContainer(POSTGRES_IMAGE, driver="asyncpg") as container:
        yield container.get_connection_url()


async def _admin(postgres_url: str, statement: str) -> None:
    # CREATE/DROP DATABASE cannot run inside a transaction.
    engine = create_async_engine(postgres_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture
def database_url(postgres_url: str) -> Iterator[str]:
    """URL of a new, empty database, dropped after the test."""
    name = f"test_{uuid.uuid4().hex}"
    asyncio.run(_admin(postgres_url, f'CREATE DATABASE "{name}"'))
    yield f"{postgres_url.rsplit('/', 1)[0]}/{name}"
    asyncio.run(_admin(postgres_url, f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def migrated_database_url(database_url: str) -> str:
    migrations.upgrade(database_url)
    return database_url


def make_app(database_url: str = UNREACHABLE_DATABASE_URL, **settings: Any) -> FastAPI:
    return create_app(Settings(database_url=database_url, **settings))


def run_sql(database_url: str, statement: str, **parameters: Any) -> list[Any]:
    """Run one statement directly against a test database; rows of a query, else nothing."""

    async def run() -> list[Any]:
        engine = create_async_engine(database_url)
        try:
            async with engine.begin() as connection:
                result = await connection.execute(text(statement), parameters)
                return list(result) if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


@pytest.fixture
def seeded_database_url(migrated_database_url: str) -> str:
    """A migrated database that has the test users."""

    async def seed() -> None:
        engine = create_async_engine(migrated_database_url)
        try:
            await access.seed_test_users(async_sessionmaker(engine))
        finally:
            await engine.dispose()

    asyncio.run(seed())
    return migrated_database_url


@pytest.fixture
def client(migrated_database_url: str) -> Iterator[TestClient]:
    with TestClient(make_app(migrated_database_url)) as test_client:
        yield test_client
