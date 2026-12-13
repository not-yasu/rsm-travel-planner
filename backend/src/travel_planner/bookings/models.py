"""Tables owned by the bookings module (ADR-0010)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_planner.db import Base

# In progress: the outcome is not final yet.
ACTIVE = ("requested", "submitting", "pending", "unknown")
# Final: these never change. A new attempt is a new booking record.
FINAL = ("confirmed", "failed", "rejected", "needs_confirmation")
# While one of these exists for an item, the item cannot be booked again or removed.
HOLDING = (*ACTIVE, "confirmed")


class BookingRecord(Base):
    """One attempt to book an itinerary item: the intent, and what became of it."""

    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('requested', 'submitting', 'pending', 'unknown', "
            "'confirmed', 'failed', 'rejected', 'needs_confirmation')",
            name="status",
        ),
        UniqueConstraint("item_id", "attempt"),
        # At most one booking in progress or confirmed per item: repeated requests find
        # it instead of creating another (ADR-0010).
        Index(
            "uq_bookings_item_id_holding",
            "item_id",
            unique=True,
            postgresql_where=text(
                "status IN ('requested', 'submitting', 'pending', 'unknown', 'confirmed')"
            ),
        ),
        Index("ix_bookings_trip_id_created_at", "trip_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    # Kept without a foreign key: the record outlives an item removed after a failure.
    item_id: Mapped[uuid.UUID]
    offer_id: Mapped[str] = mapped_column(Text)
    attempt: Mapped[int]
    # What the provider deduplicates by. Fixed when the intent is recorded, before any
    # call, so every retry and every worker sends the same ones.
    client_reference: Mapped[str] = mapped_column(Text, unique=True)
    idempotency_key: Mapped[str] = mapped_column(Text, unique=True)
    status: Mapped[str] = mapped_column(Text, default="requested", server_default="requested")
    # The terms the user reviewed and accepted (USD, ADR-0012).
    accepted_revision: Mapped[str] = mapped_column(Text)
    accepted_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # The offer as the user reviewed it; replaced by the provider's own accepted snapshot
    # once it accepts the booking. Never follows later price changes.
    offer: Mapped[dict[str, Any]] = mapped_column(JSONB)
    provider_booking_id: Mapped[str | None] = mapped_column(Text)
    # The provider's reason when the booking failed, or ours when it was refused.
    failure_code: Mapped[str | None] = mapped_column(Text)
    failure_message: Mapped[str | None] = mapped_column(Text)
    # Automatic reconciliation gave up or found something that should not happen.
    needs_review: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Provider calls made without learning the outcome since the status last changed.
    tries: Mapped[int] = mapped_column(default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookingEventRecord(Base):
    """Append-only history of a booking: every change of status and why."""

    __tablename__ = "booking_events"
    __table_args__ = (Index("ix_booking_events_booking_id_id", "booking_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    booking_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    cause: Mapped[str] = mapped_column(Text)
