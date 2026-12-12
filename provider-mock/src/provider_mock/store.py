"""SQLite persistence and the controllable clock.

Every request runs in a ``BEGIN IMMEDIATE`` transaction, which takes SQLite's write lock up
front, so requests that read and write are serialized. That is what makes idempotent booking
creation safe under concurrent identical requests. WAL mode with ``synchronous=FULL`` makes a
commit durable before the response is sent, so accepted bookings, references and idempotency
records survive restarts.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS clock (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    offset_seconds INTEGER NOT NULL DEFAULT 0,
    frozen_at TEXT
);
INSERT OR IGNORE INTO clock (id, offset_seconds) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS quotes (
    offer_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    price TEXT NOT NULL,
    available INTEGER NOT NULL,
    valid_until TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS offer_overrides (
    offer_id TEXT PRIMARY KEY,
    price TEXT,
    available INTEGER
);

CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY,
    caller TEXT NOT NULL,
    client_reference TEXT NOT NULL,
    offer TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'failed')),
    resolves_at TEXT,
    resolves_to TEXT CHECK (resolves_to IN ('confirmed', 'failed')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (caller, client_reference)
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    caller TEXT NOT NULL,
    key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    booking_id TEXT NOT NULL REFERENCES bookings (id),
    created_at TEXT NOT NULL,
    PRIMARY KEY (caller, key)
);

CREATE TABLE IF NOT EXISTS faults (
    target TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    delay_ms INTEGER NOT NULL,
    retry_after_seconds INTEGER NOT NULL,
    remaining INTEGER
);

CREATE TABLE IF NOT EXISTS booking_outcome (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL,
    pending_seconds INTEGER,
    resolves_to TEXT NOT NULL,
    remaining INTEGER
);
"""

_RESETTABLE = ("idempotency_keys", "bookings", "quotes", "offer_overrides", "faults")


def to_iso(moment: datetime) -> str:
    """UTC timestamp with a ``Z`` suffix, the format used for provider instants."""
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text)


@dataclass(frozen=True)
class Tx:
    """An open transaction and the provider clock's reading when it started."""

    conn: sqlite3.Connection
    now: datetime


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, autocommit=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    @contextmanager
    def transaction(self) -> Iterator[Tx]:
        """Serialized transaction: commits on success, rolls back on any exception."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield Tx(conn, _read_clock(conn))
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def reset(self) -> None:
        """Delete every booking, quote, override and fault, and restore the real clock."""
        with self.transaction() as tx:
            for table in _RESETTABLE:  # fixed table names, not user input
                tx.conn.execute(f"DELETE FROM {table}")  # noqa: S608
            tx.conn.execute("DELETE FROM booking_outcome")
            tx.conn.execute("UPDATE clock SET offset_seconds = 0, frozen_at = NULL")


def _real_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _read_clock(conn: sqlite3.Connection) -> datetime:
    row = conn.execute("SELECT offset_seconds, frozen_at FROM clock WHERE id = 1").fetchone()
    if row["frozen_at"] is not None:
        return from_iso(row["frozen_at"])
    return _real_now() + timedelta(seconds=row["offset_seconds"])


def set_clock(tx: Tx, moment: datetime, *, frozen: bool) -> None:
    """Make the provider clock read ``moment``; it keeps running unless frozen."""
    if frozen:
        tx.conn.execute(
            "UPDATE clock SET offset_seconds = 0, frozen_at = ?",
            (to_iso(moment.replace(microsecond=0)),),
        )
    else:
        offset = round((moment - _real_now()).total_seconds())
        tx.conn.execute("UPDATE clock SET offset_seconds = ?, frozen_at = NULL", (offset,))


def advance_clock(tx: Tx, seconds: int) -> None:
    row = tx.conn.execute("SELECT frozen_at FROM clock WHERE id = 1").fetchone()
    if row["frozen_at"] is not None:
        moment = from_iso(row["frozen_at"]) + timedelta(seconds=seconds)
        tx.conn.execute("UPDATE clock SET frozen_at = ?", (to_iso(moment),))
    else:
        tx.conn.execute("UPDATE clock SET offset_seconds = offset_seconds + ?", (seconds,))


def clock_is_frozen(tx: Tx) -> bool:
    row = tx.conn.execute("SELECT frozen_at FROM clock WHERE id = 1").fetchone()
    return row["frozen_at"] is not None
