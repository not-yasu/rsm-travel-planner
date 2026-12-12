"""Application factory and process entry points."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import APIRouter, Depends, FastAPI

from travel_planner import access, health, migrations, search, trips
from travel_planner.config import Settings
from travel_planner.db import create_engine, session_factory
from travel_planner.observability import RequestContextMiddleware, configure_logging
from travel_planner.problems import install_problem_handlers
from travel_planner.provider import ProviderClient


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url.get_secret_value())
        app.state.engine = engine
        app.state.sessions = session_factory(engine)
        app.state.expected_schema = migrations.expected_schema()
        token = settings.provider_token
        provider = ProviderClient(
            settings.provider_base_url,
            token.get_secret_value() if token else "",
            timeout_seconds=settings.provider_timeout_seconds,
        )
        app.state.provider = provider
        app.state.searches = search.Searches(
            app.state.sessions, provider, ttl_seconds=settings.search_ttl_seconds
        )
        try:
            yield
        finally:
            await provider.aclose()
            await engine.dispose()

    app = FastAPI(
        title="RSM Travel Planner API",
        version="0.1.0",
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
    app.include_router(api)
    return app


def _settings() -> Settings:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    return settings


def _api_settings() -> Settings:
    settings = _settings()
    if settings.provider_token is None:
        raise SystemExit("PROVIDER_TOKEN is required to run the API.")
    return settings


def create_app_from_env() -> FastAPI:
    """App factory for ``uvicorn --factory --reload`` during development."""
    return create_app(_api_settings())


def main() -> None:
    """Run the API server (``travel-planner-api``)."""
    settings = _api_settings()
    uvicorn.run(
        create_app(settings),
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=20,
    )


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
