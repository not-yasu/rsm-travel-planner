"""Application factory and process entry points."""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from importlib import metadata
from types import FrameType

import anthropic
import uvicorn
from fastapi import APIRouter, Depends, FastAPI

from travel_planner import (
    access,
    assistant,
    bookings,
    documents,
    health,
    jobs,
    live,
    migrations,
    search,
    trips,
)
from travel_planner.config import Settings
from travel_planner.db import Sessions, create_engine, session_factory
from travel_planner.observability import RequestContextMiddleware, configure_logging
from travel_planner.problems import install_problem_handlers
from travel_planner.provider import ProviderClient


def _provider(settings: Settings) -> ProviderClient:
    token = settings.provider_token
    return ProviderClient(
        settings.provider_base_url,
        token.get_secret_value() if token else "",
        timeout_seconds=settings.provider_timeout_seconds,
    )


def _bookings(
    settings: Settings, sessions: Sessions, provider: ProviderClient
) -> bookings.Bookings:
    return bookings.Bookings(
        sessions,
        provider,
        retry_base_seconds=settings.booking_retry_base_seconds,
        retry_max_seconds=settings.booking_retry_max_seconds,
        reconcile_days=settings.booking_reconcile_days,
    )


def _documents(settings: Settings, sessions: Sessions) -> documents.Documents:
    return documents.Documents(
        sessions,
        documents.LocalStorage(settings.documents_dir),
        max_tries=settings.document_max_tries,
        retry_base_seconds=settings.booking_retry_base_seconds,
        retry_max_seconds=settings.booking_retry_max_seconds,
    )


def _assistant_model(settings: Settings) -> assistant.AnthropicModel | None:
    key = settings.anthropic_api_key
    if key is None:
        return None
    # The SDK retries what retrying can help (connection errors, 429, 5xx) twice.
    return assistant.AnthropicModel(
        anthropic.AsyncAnthropic(
            api_key=key.get_secret_value(), timeout=settings.assistant_timeout_seconds
        )
    )


def create_app(settings: Settings, *, assistant_model: assistant.Model | None = None) -> FastAPI:
    """The API. ``assistant_model`` replaces the Anthropic model, as tests do (ADR-0021)."""
    tokens = assistant.Tokens(ttl_seconds=int(settings.assistant_timeout_seconds) + 60)
    mcp_server = assistant.build_server(lambda: app.state.readers, tokens)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        database_url = settings.database_url.get_secret_value()
        engine = create_engine(database_url)
        # The MCP tools read through it: PostgreSQL rejects any write (ADR-0034).
        read_only_engine = create_engine(database_url, read_only=True)
        app.state.engine = engine
        app.state.sessions = session_factory(engine)
        app.state.expected_schema = migrations.expected_schema()
        provider = _provider(settings)
        app.state.provider = provider
        app.state.bookings = _bookings(settings, app.state.sessions, provider)
        app.state.documents = _documents(settings, app.state.sessions)
        hub = live.Hub(database_url, ping_seconds=settings.live_heartbeat_seconds)
        app.state.hub = hub
        listener = asyncio.create_task(hub.run(), name="live-listener")
        app.state.searches = search.Searches(
            app.state.sessions, provider, ttl_seconds=settings.search_ttl_seconds
        )
        app.state.readers = assistant.Readers(
            session_factory(read_only_engine), app.state.searches, provider
        )
        owned_model = _assistant_model(settings) if assistant_model is None else None
        model = assistant_model or owned_model
        app.state.assistant = (
            None
            if model is None
            else assistant.Assistant(
                app=app,
                model=model,
                tokens=tokens,
                model_name=settings.assistant_model,
                effort=settings.assistant_effort,
                max_tool_rounds=settings.assistant_max_tool_rounds,
                timeout_seconds=settings.assistant_timeout_seconds,
            )
        )
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            hub.close()
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener
            if owned_model is not None:
                await owned_model.aclose()
            await provider.aclose()
            await read_only_engine.dispose()
            await engine.dispose()

    app = FastAPI(
        title="RSM Travel Planner API",
        version=metadata.version("travel-planner"),
        lifespan=lifespan,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    install_problem_handlers(app)
    app.include_router(health.router)
    # Everything under /api is reachable with the session cookie, so all of it is CSRF-checked.
    api = APIRouter(prefix="/api", dependencies=[Depends(access.require_csrf_header)])
    api.include_router(access.router)
    api.include_router(trips.router)
    api.include_router(search.router)
    api.include_router(bookings.router)
    api.include_router(documents.router)
    api.include_router(assistant.router)
    api.include_router(live.router)
    app.include_router(api)
    # Bearer tokens, not the session cookie, so outside /api and its CSRF check.
    app.mount("/mcp", assistant.mcp_app(mcp_server))
    return app


def _settings() -> Settings:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    return settings


def _api_settings() -> Settings:
    settings = _settings()
    if settings.provider_token is None:
        raise SystemExit("PROVIDER_TOKEN is required to run the API and the worker.")
    return settings


def create_app_from_env() -> FastAPI:
    """App factory for ``uvicorn --factory --reload`` during development."""
    return create_app(_api_settings())


class Server(uvicorn.Server):
    """Uvicorn, ending live update streams as soon as it is asked to stop.

    Uvicorn waits for open connections before shutting down; an event stream never ends by
    itself, so without this every stop would take the whole graceful timeout.
    """

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        app = self.config.app
        if isinstance(app, FastAPI) and isinstance(getattr(app.state, "hub", None), live.Hub):
            app.state.hub.close_threadsafe()
        super().handle_exit(sig, frame)


def main() -> None:
    """Run the API server (``travel-planner-api``)."""
    settings = _api_settings()
    config = uvicorn.Config(
        create_app(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=20,
    )
    Server(config).run()


@asynccontextmanager
async def worker_for(settings: Settings) -> AsyncIterator[jobs.Worker]:
    """A worker with its own database pool and provider client, closed on exit."""
    engine = create_engine(settings.database_url.get_secret_value())
    provider = _provider(settings)
    try:
        sessions = session_factory(engine)
        trip_documents = _documents(settings, sessions)
        handlers = _bookings(settings, sessions, provider).handlers() | trip_documents.handlers()
        yield jobs.Worker(
            sessions,
            handlers,
            poll_seconds=settings.worker_poll_seconds,
            chores=trip_documents.chores(),
        )
    finally:
        await provider.aclose()
        await engine.dispose()


async def _work(settings: Settings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        # Finish the job in hand, then exit. What was not started stays queued.
        signal.signal(signum, lambda *_: loop.call_soon_threadsafe(stop.set))
    async with worker_for(settings) as worker:
        await worker.run(stop)


def worker() -> None:
    """Run the background worker (``travel-planner-worker``)."""
    asyncio.run(_work(_api_settings()))


def openapi() -> None:
    """Print the API's OpenAPI document (``travel-planner-openapi``).

    The frontend's typed client is generated from it (ADR-0023); CI fails when the
    committed copy is out of date. Needs no database or configuration.
    """
    settings = Settings(database_url="postgresql+asyncpg://openapi@localhost/openapi")
    document = create_app(settings).openapi()
    # Bytes, so Windows does not turn the line endings into CRLF.
    sys.stdout.buffer.write((json.dumps(document, indent=2, sort_keys=True) + "\n").encode())


def migrate() -> None:
    """Apply pending migrations and exit (``travel-planner-migrate``)."""
    settings = _settings()
    migrations.upgrade(settings.database_url.get_secret_value())


async def _seed(database_url: str) -> None:
    engine = create_engine(database_url)
    try:
        await access.seed_test_users(session_factory(engine))
    finally:
        await engine.dispose()


def seed() -> None:
    """Create the test users and exit (``travel-planner-seed``). Development only."""
    settings = _settings()
    if not settings.auth_dev_login:
        raise SystemExit("AUTH_DEV_LOGIN is not enabled: refusing to create test users.")
    asyncio.run(_seed(settings.database_url.get_secret_value()))
