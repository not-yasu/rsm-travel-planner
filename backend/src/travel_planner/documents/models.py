"""Tables of the documents module."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_planner.db import Base

# In progress: the worker has work to do. Final until someone retries or a repair starts.
ACTIVE = ("waiting", "in_progress")


class DocumentRecord(Base):
    """A trip document: the snapshot it represents, and the file rendered from it."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('waiting', 'in_progress', 'ready', 'failed')",
            name="status",
        ),
        # A document is ready only with the checksum and size of its stored file.
        CheckConstraint(
            "status <> 'ready' OR (sha256 IS NOT NULL AND size_bytes IS NOT NULL)",
            name="ready_has_file",
        ),
        # Repeated requests for the same content while it is generated find the same
        # document. Set only while a requested document is in progress (ADR-0033).
        Index("uq_documents_trip_id_request_key", "trip_id", "request_key", unique=True),
        Index("ix_documents_trip_id_created_at", "trip_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(Text, default="waiting", server_default="waiting")
    # What the document shows, frozen when it was requested. Never changes.
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    snapshot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # SHA-256 of the snapshot's content: equal for documents that show the same thing.
    fingerprint: Mapped[str] = mapped_column(Text)
    request_key: Mapped[str | None] = mapped_column(Text)
    trip_version: Mapped[int]
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    # Of the stored file, recorded only once it is completely written.
    sha256: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None]
    # Rendering attempts since it was requested or last retried.
    tries: Mapped[int] = mapped_column(default=0, server_default="0")
    # Times its stored file was found missing or damaged and generated again.
    repairs: Mapped[int] = mapped_column(default=0, server_default="0")
    # Why it failed, or why the last attempt did not finish.
    failure: Mapped[str | None] = mapped_column(Text)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
