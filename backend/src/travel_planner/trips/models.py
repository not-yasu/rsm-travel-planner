"""Tables owned by the trips module."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from travel_planner.db import Base


class TripRecord(Base):
    __tablename__ = "trips"
    # The API validates first and explains; these hold whatever path the write takes.
    __table_args__ = (
        CheckConstraint("cardinality(destinations) >= 1", name="has_destination"),
        CheckConstraint("end_date >= start_date", name="dates_in_order"),
        CheckConstraint("budget > 0", name="budget_positive"),
        CheckConstraint("travelers BETWEEN 1 AND 20", name="travelers_in_range"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text)
    # In visiting order. Edited with the trip, under its version (ADR-0028).
    destinations: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # Calendar dates at the destination, not instants.
    start_date: Mapped[date]
    end_date: Mapped[date]
    # The party size; searches use it unless told otherwise (ADR-0030).
    travelers: Mapped[int]
    # USD (ADR-0012).
    budget: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # Incremented by every update; writers must present the one they read (ADR-0009).
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))


class ItineraryItemRecord(Base):
    """A provider offer selected for a trip, with the terms the provider quoted."""

    __tablename__ = "itinerary_items"
    __table_args__ = (
        # An offer is in an itinerary at most once, so adding it is idempotent (ADR-0029).
        UniqueConstraint("trip_id", "offer_id"),
        Index("ix_itinerary_items_trip_id_position", "trip_id", "position"),
        CheckConstraint("category IN ('transport', 'accommodation', 'activity')", name="category"),
        CheckConstraint("ends_at > starts_at", name="ends_after_start"),
        CheckConstraint("price >= 0", name="price_not_negative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    offer_id: Mapped[str] = mapped_column(Text)
    provider_id: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    destination: Mapped[str] = mapped_column(Text)
    origin: Mapped[str | None] = mapped_column(Text)
    # Instants, plus the provider's UTC offset in minutes: timestamptz keeps the instant
    # but not the local time at the place, which decides the day an item belongs to.
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    starts_utc_offset: Mapped[int]
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_utc_offset: Mapped[int]
    travelers: Mapped[int]
    # USD total for all travelers and the whole offer: an estimate, never confirmed here.
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    revision: Mapped[str] = mapped_column(Text)
    available: Mapped[bool]
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    restrictions: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # When these terms were read from the provider.
    quoted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Set by the bookings module while a booking of this item is in progress or
    # confirmed: a held item is not removed or re-quoted (ADR-0031).
    held: Mapped[bool] = mapped_column(default=False, server_default="false")
    # Unbounded NUMERIC: a moved item takes the midpoint of its neighbours (ADR-0029).
    position: Mapped[Decimal] = mapped_column(Numeric)
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
