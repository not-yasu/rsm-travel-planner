"""Migrations apply, roll back, match the models, and tolerate concurrent migrators."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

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


# The travel-planner-migrate entry point, run with this interpreter.
MIGRATE_COMMAND = [sys.executable, "-c", "from travel_planner.app import migrate; migrate()"]


def test_concurrent_migrate_commands_apply_each_revision_once(database_url: str) -> None:
    # Separate processes, like several migrate jobs starting at once. Threads would not do:
    # Alembic keeps its migration context in a module-level proxy that is not thread-safe.
    environment = {**os.environ, "DATABASE_URL": database_url, "LOG_FORMAT": "json"}
    processes = [
        # Fixed command built from sys.executable; no untrusted input.
        subprocess.Popen(  # noqa: S603
            MIGRATE_COMMAND,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    try:
        for process in processes:
            _, errors = process.communicate(timeout=60)
            assert process.returncode == 0, errors
    finally:
        for process in processes:
            process.kill()

    assert sorted(_with_connection(database_url, _version_rows)) == sorted(
        migrations.expected_schema().heads
    )
