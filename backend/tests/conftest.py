"""Fixtures: a real PostgreSQL with a fresh database per test (ADR-0022).

PostgreSQL runs in testcontainers. Where Docker is not available, TEST_POSTGRES_URL points
the tests at an existing server instead, as a user allowed to create databases.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from travel_planner import access, migrations
from travel_planner.access.api import CSRF_HEADER
from travel_planner.app import create_app, worker_for
from travel_planner.assistant import Model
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
    """The API with these settings; ``model`` replaces the Anthropic model."""
    model: Model | None = settings.pop("model", None)
    return create_app(Settings(database_url=database_url, **settings), assistant_model=model)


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


def work(database_url: str, **settings: Any) -> int:
    """Run a worker, as its own process would, until no job is due. How many it ran."""

    async def run() -> int:
        ran = 0
        async with worker_for(Settings(database_url=database_url, **settings)) as worker:
            while await worker.run_once():
                ran += 1
        return ran

    return asyncio.run(run())


def make_jobs_due(database_url: str) -> None:
    """Skip the wait before queued jobs run again, instead of sleeping through a backoff."""
    run_sql(database_url, "UPDATE jobs SET run_at = now() WHERE status = 'queued'")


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


SignIn = Callable[[str], TestClient]


@contextmanager
def signed_in_clients(database_url: str, **settings: Any) -> Iterator[SignIn]:
    """Open browser-like clients signed in as test users. Each one is its own API process."""
    options = {"auth_dev_login": True, "session_cookie_secure": False, **settings}
    with ExitStack() as stack:

        def open_client(email: str) -> TestClient:
            app = make_app(database_url, **options)
            client = stack.enter_context(TestClient(app, headers={CSRF_HEADER: "test"}))
            assert client.post("/api/auth/dev-login", json={"email": email}).status_code == 200
            return client

        yield open_client


PROVIDER_MOCK_PROJECT = Path(__file__).resolve().parents[2] / "provider-mock"
PROVIDER_TOKEN = "test-provider-token"
PROVIDER_CONTROL_TOKEN = "test-control-token"


@dataclass(frozen=True)
class ProviderMock:
    """The provider mock, running as its own process and reached only over HTTP (ADR-0022)."""

    url: str

    @property
    def settings(self) -> dict[str, Any]:
        """Backend settings that point the application at this provider."""
        return {
            "provider_base_url": f"{self.url}/v1",
            "provider_token": PROVIDER_TOKEN,
            "provider_timeout_seconds": 1,
        }

    def control(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Call the mock's scenario API. Tests do; the application never does."""
        response = httpx2.request(
            method,
            f"{self.url}/_control{path}",
            json=body,
            headers={"X-Control-Token": PROVIDER_CONTROL_TOKEN},
            timeout=10,
        )
        assert response.status_code < 300, response.text
        return response.json() if response.content else None

    def offer(self, offer_id: str) -> dict[str, Any]:
        """What the provider itself says about an offer right now."""
        response = httpx2.get(
            f"{self.url}/v1/offers/{offer_id}",
            headers={"Authorization": f"Bearer {PROVIDER_TOKEN}"},
            timeout=10,
        )
        assert response.status_code == 200, response.text
        offer: dict[str, Any] = response.json()
        return offer


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port: int = listener.getsockname()[1]
        return port


def _provider_mock_python() -> Path:
    # Its own project and environment: the backend never imports the mock.
    # Fixed commands; no untrusted input.
    subprocess.run(  # noqa: S603
        ["uv", "sync", "--locked", "--no-dev", "--project", str(PROVIDER_MOCK_PROJECT)],  # noqa: S607
        check=True,
        capture_output=True,
        timeout=300,
    )
    scripts = "Scripts/python.exe" if sys.platform == "win32" else "bin/python"
    return PROVIDER_MOCK_PROJECT / ".venv" / scripts


@pytest.fixture(scope="session")
def provider_mock_process(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ProviderMock]:
    port = _free_port()
    environment = {
        **os.environ,
        "PROVIDER_MOCK_HOST": "127.0.0.1",
        "PROVIDER_MOCK_PORT": str(port),
        "PROVIDER_MOCK_TOKENS": PROVIDER_TOKEN,
        "PROVIDER_MOCK_CONTROL_TOKEN": PROVIDER_CONTROL_TOKEN,
        "PROVIDER_MOCK_DATABASE_PATH": str(tmp_path_factory.mktemp("provider") / "mock.sqlite3"),
    }
    process = subprocess.Popen(  # noqa: S603
        [str(_provider_mock_python()), "-c", "from provider_mock.app import main; main()"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    mock = ProviderMock(f"http://127.0.0.1:{port}")
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx2.get(f"{mock.url}/healthz", timeout=1).status_code == 200:
                    break
            except httpx2.TransportError:
                pass
            assert process.poll() is None, "the provider mock exited while starting"
            assert time.monotonic() < deadline, "the provider mock did not start in time"
            time.sleep(0.1)
        yield mock
    finally:
        process.terminate()
        process.wait(timeout=10)


@pytest.fixture
def provider_mock(provider_mock_process: ProviderMock) -> Iterator[ProviderMock]:
    """The provider mock in its initial state, restored after the test."""
    provider_mock_process.control("POST", "/reset")
    yield provider_mock_process
    provider_mock_process.control("POST", "/reset")
