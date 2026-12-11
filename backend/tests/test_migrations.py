"""Migrations apply, roll back, match the models, and tolerate concurrent migrators."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

from travel_planner import app as entrypoints
from travel_planner import migrations, models  # noqa: F401  (registers the models)
from travel_planner.db import Base


def _with_connection[T](database_url: str, work: Callable[[Connection], T]) -> T:
    async def run() -> T:
        engine = create_async_engine(database_url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(work)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _version_rows(connection: Connection) -> list[str]:
    return list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())


def test_upgrade_downgrade_upgrade(database_url: str) -> None:
    heads = migrations.expected_schema().heads

    migrations.upgrade(database_url)
    assert _with_connection(database_url, migrations.current_revisions) == heads

    migrations.downgrade(database_url, "base")
    assert _with_connection(database_url, migrations.current_revisions) == frozenset()

    migrations.upgrade(database_url)
    assert _with_connection(database_url, migrations.current_revisions) == heads


def test_models_and_migrations_describe_the_same_schema(migrated_database_url: str) -> None:
    def differences(connection: Connection) -> list[Any]:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        return list(compare_metadata(context, Base.metadata))

    assert _with_connection(migrated_database_url, differences) == []


def test_concurrent_migrators_apply_each_revision_once(database_url: str) -> None:
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in [pool.submit(migrations.upgrade, database_url) for _ in range(4)]:
            future.result()

    assert sorted(_with_connection(database_url, _version_rows)) == sorted(
        migrations.expected_schema().heads
    )


def test_migrate_command_reads_the_environment(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)

    entrypoints.migrate()

    assert (
        _with_connection(database_url, migrations.current_revisions)
        == migrations.expected_schema().heads
    )
