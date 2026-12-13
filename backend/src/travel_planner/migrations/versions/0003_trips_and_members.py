"""Trips and their members (ADR-0009, ADR-0017, ADR-0028).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamp(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("destinations", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("budget", sa.Numeric(12, 2), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.CheckConstraint("cardinality(destinations) >= 1", name=op.f("ck_trips_has_destination")),
        sa.CheckConstraint("end_date >= start_date", name=op.f("ck_trips_dates_in_order")),
        sa.CheckConstraint("budget > 0", name=op.f("ck_trips_budget_positive")),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_trips_updated_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trips")),
    )
    op.create_table(
        "trip_members",
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint(
            "role IN ('viewer', 'editor', 'organizer')", name=op.f("ck_trip_members_role")
        ),
        sa.ForeignKeyConstraint(
            ["trip_id"],
            ["trips.id"],
            name=op.f("fk_trip_members_trip_id_trips"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_trip_members_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("trip_id", "user_id", name=op.f("pk_trip_members")),
    )
    op.create_index(op.f("ix_trip_members_user_id"), "trip_members", ["user_id"])
    op.create_index(
        "uq_trip_members_one_organizer",
        "trip_members",
        ["trip_id"],
        unique=True,
        postgresql_where=sa.text("role = 'organizer'"),
    )


def downgrade() -> None:
    op.drop_table("trip_members")
    op.drop_table("trips")
