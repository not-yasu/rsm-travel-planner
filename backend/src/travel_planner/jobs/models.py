"""The job queue's table (ADR-0006)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from travel_planner.db import Base


class JobRecord(Base):
    """Work to do outside a request. Inserted in the transaction that causes it."""

    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'failed')", name="status"),
        Index("ix_jobs_status_run_at", "status", "run_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(Text)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    # At most one unfinished job per key, so asking twice does not do the work twice.
    key: Mapped[str | None] = mapped_column(Text, unique=True)
    # A finished job is deleted; "failed" stays for an operator to see.
    status: Mapped[str] = mapped_column(Text, default="queued", server_default="queued")
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # While running: when another worker may take it over, because this one is presumed dead.
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Every claim increments it; a worker's writes carry the number it claimed with.
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    # Consecutive crashes or unexpected errors; an ordinary "try again later" resets it.
    failures: Mapped[int] = mapped_column(default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
