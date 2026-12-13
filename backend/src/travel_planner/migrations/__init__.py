"""Schema migrations (Alembic) and the commands that apply and inspect them.

Migrations run as a separate step (the ``migrate`` service, a release job in production),
never on application startup, so replicas cannot race (ADR-0005).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

SCRIPT_LOCATION = "travel_planner:migrations"


def alembic_config(database_url: str | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", SCRIPT_LOCATION)
    if database_url is not None:
        # Passed as an attribute, not an option: configparser would mangle '%' in passwords.
        config.attributes["database_url"] = database_url
    return config


def upgrade(database_url: str, revision: str = "head") -> None:
    command.upgrade(alembic_config(database_url), revision)


def downgrade(database_url: str, revision: str) -> None:
    command.downgrade(alembic_config(database_url), revision)


SchemaStatus = Literal["current", "pending", "ahead"]


@dataclass(frozen=True)
class ExpectedSchema:
    """The schema revisions this code knows, and the heads it expects."""

    heads: frozenset[str]
    known: frozenset[str]

    def status(self, current: frozenset[str]) -> SchemaStatus:
        """Compare the database's revisions with this code's.

        ``ahead`` means newer code already migrated the database. Under expand/contract
        (ADR-0005) this code stays compatible, so a replica still on the previous release
        keeps serving during a rolling deploy instead of failing its readiness check.
        """
        if current == self.heads:
            return "current"
        if not current or current <= self.known:
            return "pending"
        return "ahead"


def expected_schema() -> ExpectedSchema:
    script = ScriptDirectory.from_config(alembic_config())
    return ExpectedSchema(
        heads=frozenset(script.get_heads()),
        known=frozenset(revision.revision for revision in script.walk_revisions()),
    )


def current_revisions(connection: Connection) -> frozenset[str]:
    """Revisions the database is at (empty before the first migration)."""
    return frozenset(MigrationContext.configure(connection).get_current_heads())
