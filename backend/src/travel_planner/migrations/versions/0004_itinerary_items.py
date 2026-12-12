"""Itinerary items: selected provider offers with the terms quoted (ADR-0009, ADR-0029).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _instant(name: str, *, default_now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.func.now() if default_now else None,
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "itinerary_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("trip_id", sa.Uuid(), nullable=False),
        sa.Column("offer_id", sa.Text(), nullable=False),
        sa.Column("provider_id", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("destination", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=True),
        _instant("starts_at"),
        sa.Column("starts_utc_offset", sa.Integer(), nullable=False),
        _instant("ends_at"),
        sa.Column("ends_utc_offset", sa.Integer(), nullable=False),
        sa.Column("travelers", sa.Integer(), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=False),
        sa.Column("revision", sa.Text(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        _instant("valid_until"),
        sa.Column("restrictions", postgresql.ARRAY(sa.Text()), nullable=False),
        _instant("quoted_at", default_now=True),
        sa.Column("position", sa.Numeric(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        _instant("created_at", default_now=True),
        _instant("updated_at", default_now=True),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        sa.CheckConstraint(
            "category IN ('transport', 'accommodation', 'activity')",
            name=op.f("ck_itinerary_items_category"),
        ),
        sa.CheckConstraint("ends_at > starts_at", name=op.f("ck_itinerary_items_ends_after_start")),
        sa.CheckConstraint("price >= 0", name=op.f("ck_itinerary_items_price_not_negative")),
        sa.ForeignKeyConstraint(
            ["trip_id"],
            ["trips.id"],
            name=op.f("fk_itinerary_items_trip_id_trips"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_itinerary_items_updated_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_itinerary_items")),
        sa.UniqueConstraint(
            "trip_id", "offer_id", name=op.f("uq_itinerary_items_trip_id_offer_id")
        ),
    )
    op.create_index(
        op.f("ix_itinerary_items_trip_id_position"), "itinerary_items", ["trip_id", "position"]
    )


def downgrade() -> None:
    op.drop_table("itinerary_items")
