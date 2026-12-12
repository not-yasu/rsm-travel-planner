"""Use cases: test users, signing in, resolving a session and signing out.

Each function runs in its own transaction, committed before it returns. Expiry is decided
by the database clock, so every API replica agrees on it.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner.access.models import SessionRecord, UserRecord

type Sessions = async_sessionmaker[AsyncSession]

# Test identities (ADR-0016); example.test is reserved and never routable. Trip roles are
# per trip, so none of them is an organizer, editor or viewer by itself.
TEST_USERS = (
    ("alice@example.test", "Alice Martin"),
    ("bruno@example.test", "Bruno Silva"),
    ("carla@example.test", "Carla Rossi"),
    ("diego@example.test", "Diego Torres"),
)


@dataclass(frozen=True, slots=True)
class User:
    """A signed-in or selectable person, as other modules see one."""

    id: uuid.UUID
    email: str
    display_name: str


def _user(record: UserRecord) -> User:
    return User(id=record.id, email=record.email, display_name=record.display_name)


def _hash(token: str) -> bytes:
    # A fast hash is enough: the token is 256 random bits, not a guessable password.
    return hashlib.sha256(token.encode()).digest()


async def seed_test_users(sessions: Sessions) -> None:
    """Create or update the test users. Safe to run any number of times."""
    statement = insert(UserRecord).values(
        [
            {"id": uuid.uuid4(), "email": email, "display_name": display_name}
            for email, display_name in TEST_USERS
        ]
    )
    async with sessions.begin() as session:
        await session.execute(
            statement.on_conflict_do_update(
                index_elements=[UserRecord.email],
                set_={"display_name": statement.excluded.display_name},
            )
        )


async def list_users(sessions: Sessions) -> list[User]:
    async with sessions() as session:
        records = await session.scalars(select(UserRecord).order_by(UserRecord.email))
        return [_user(record) for record in records]


async def log_in(
    sessions: Sessions, email: str, *, ttl: timedelta, replacing: str | None = None
) -> tuple[User, str] | None:
    """Start a session for the user with that email; ``None`` if there is no such user.

    Returns the user and the session token, which exists only in this return value and in
    the caller's cookie. ``replacing`` is the token of the session this browser already
    had, which ends here.
    """
    token = secrets.token_urlsafe(32)
    async with sessions.begin() as session:
        record = await session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        if record is None:
            return None
        if replacing is not None:
            await session.execute(
                delete(SessionRecord).where(SessionRecord.token_hash == _hash(replacing))
            )
        # Housekeeping: expired sessions are useless, and signing in is rare enough to pay.
        await session.execute(
            delete(SessionRecord).where(
                SessionRecord.user_id == record.id, SessionRecord.expires_at <= func.now()
            )
        )
        session.add(
            SessionRecord(token_hash=_hash(token), user_id=record.id, expires_at=func.now() + ttl)
        )
        return _user(record), token


async def authenticate(sessions: Sessions, token: str) -> User | None:
    """The user of an unexpired session, or ``None``."""
    async with sessions() as session:
        record = await session.scalar(
            select(UserRecord)
            .join(SessionRecord, SessionRecord.user_id == UserRecord.id)
            .where(SessionRecord.token_hash == _hash(token), SessionRecord.expires_at > func.now())
        )
        return _user(record) if record is not None else None


async def log_out(sessions: Sessions, token: str) -> None:
    """End the session. The token stops working at once, wherever it was copied."""
    async with sessions.begin() as session:
        await session.execute(delete(SessionRecord).where(SessionRecord.token_hash == _hash(token)))
