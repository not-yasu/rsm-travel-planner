"""Tables owned by the trips module."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Numeric, Text, func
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
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(Text)
    # In visiting order. Edited with the trip, under its version (ADR-0028).
    destinations: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # Calendar dates at the destination, not instants.
    start_date: Mapped[date]
    end_date: Mapped[date]
    # USD (ADR-0012).
    budget: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # Incremented by every update; writers must present the one they read (ADR-0009).
    version: Mapped[int] = mapped_column(default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
