"""Fixtures: a real PostgreSQL (testcontainers) with a fresh database per test (ADR-0022)."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from travel_planner import migrations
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
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(POSTGRES_IMAGE, driver="asyncpg") as container:
        yield container


async def _admin(postgres: PostgresContainer, statement: str) -> None:
    # CREATE/DROP DATABASE cannot run inside a transaction.
    engine = create_async_engine(postgres.get_connection_url(), isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@pytest.fixture
def database_url(postgres: PostgresContainer) -> Iterator[str]:
    """URL of a new, empty database, dropped after the test."""
    name = f"test_{uuid.uuid4().hex}"
    asyncio.run(_admin(postgres, f'CREATE DATABASE "{name}"'))
    base = postgres.get_connection_url().rsplit("/", 1)[0]
    yield f"{base}/{name}"
    asyncio.run(_admin(postgres, f'DROP DATABASE "{name}" WITH (FORCE)'))


@pytest.fixture
def migrated_database_url(database_url: str) -> str:
    migrations.upgrade(database_url)
    return database_url


def make_app(database_url: str = UNREACHABLE_DATABASE_URL) -> FastAPI:
    return create_app(Settings(database_url=database_url))


@pytest.fixture
def client(migrated_database_url: str) -> Iterator[TestClient]:
    with TestClient(make_app(migrated_database_url)) as test_client:
        yield test_client
