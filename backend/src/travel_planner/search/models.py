"""Tables owned by the search module."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_planner.db import Base


class SearchRecord(Base):
    """What the provider answered to one query, for one trip, at one time (ADR-0013).

    Immutable: it records what a person or the assistant was shown. How well each offer
    fits the trip is computed when it is read, because the itinerary and budget change.
    """

    __tablename__ = "searches"
    __table_args__ = (
        Index("ix_searches_trip_id_query_key_fetched_at", "trip_id", "query_key", "fetched_at"),
        Index("ix_searches_fetched_at", "fetched_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    # The normalized query, so equal queries compare equal.
    query_key: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    destination: Mapped[str] = mapped_column(Text)
    origin: Mapped[str | None] = mapped_column(Text)
    starts_on: Mapped[date]
    ends_on: Mapped[date]
    travelers: Mapped[int]
    # The provider's offers as received (prices as decimal strings, instants with offsets).
    offers: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    partial: Mapped[bool]
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    # The provider's clock, and ours when the answer arrived.
    searched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
