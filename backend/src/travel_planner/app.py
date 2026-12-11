"""Application factory and process entry points."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from travel_planner import health, migrations
from travel_planner.config import Settings
from travel_planner.db import create_engine, session_factory
from travel_planner.observability import RequestContextMiddleware, configure_logging
from travel_planner.problems import install_problem_handlers


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url.get_secret_value())
        app.state.engine = engine
        app.state.sessions = session_factory(engine)
        app.state.expected_schema = migrations.expected_schema()
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="RSM Travel Planner API",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url=None,
    )
    app.add_middleware(RequestContextMiddleware)
    install_problem_handlers(app)
    app.include_router(health.router)
    return app


def _settings() -> Settings:
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    return settings


def create_app_from_env() -> FastAPI:
    """App factory for ``uvicorn --factory --reload`` during development."""
    return create_app(_settings())


def main() -> None:
    """Run the API server (``travel-planner-api``)."""
    settings = _settings()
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
