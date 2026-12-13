"""Use cases: test users, sessions, trip membership and the authorization check.

Functions that take ``Sessions`` run in their own transaction, committed before they
return. Functions that take an ``AsyncSession`` join the caller's transaction, so another
module can check permissions and write in one atomic step. Session expiry is decided by
the database clock, so every API replica agrees on it.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner.access.models import SessionRecord, TripMemberRecord, UserRecord
from travel_planner.access.policy import MINIMUM_ROLE, Action, Role, allows
from travel_planner.problems import Problem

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


@dataclass(frozen=True, slots=True)
class Member:
    user: User
    role: Role


def _trip_not_found() -> Problem:
    # The same answer whether the trip does not exist or the user is not on it, so a
    # trip id reveals nothing to a nonparticipant.
    return Problem(
        404, "There is no such trip, or you are not a participant.", code="trip_not_found"
    )


_AT_LEAST = {
    Role.VIEWER: "participants",
    Role.EDITOR: "editors and the organizer",
    Role.ORGANIZER: "the organizer",
}


async def authorize(session: AsyncSession, user: User, trip_id: uuid.UUID, action: Action) -> Role:
    """The user's role on the trip, if it allows the action. Every channel calls this.

    Raises a 404 problem for a nonparticipant and a 403 problem for a participant whose
    role is not enough.
    """
    stored = await session.scalar(
        select(TripMemberRecord.role).where(
            TripMemberRecord.trip_id == trip_id, TripMemberRecord.user_id == user.id
        )
    )
    if stored is None:
        raise _trip_not_found()
    role = Role(stored)
    if not allows(role, action):
        required = MINIMUM_ROLE[action]
        raise Problem(
            403,
            f"Your role on this trip is {role}; only {_AT_LEAST[required]} can {action}.",
            code="role_not_allowed",
            extra={"role": role, "required_role": required},
        )
    return role


async def add_organizer(session: AsyncSession, trip_id: uuid.UUID, user: User) -> None:
    """Make the user the organizer of a trip created in the same transaction."""
    session.add(TripMemberRecord(trip_id=trip_id, user_id=user.id, role=Role.ORGANIZER))
    await session.flush()


async def trip_roles(session: AsyncSession, user: User) -> dict[uuid.UUID, Role]:
    """Every trip the user participates in, with their role there."""
    rows = await session.execute(
        select(TripMemberRecord.trip_id, TripMemberRecord.role).where(
            TripMemberRecord.user_id == user.id
        )
    )
    return {trip_id: Role(role) for trip_id, role in rows}


async def users_by_id(session: AsyncSession, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, User]:
    records = await session.scalars(select(UserRecord).where(UserRecord.id.in_(set(ids))))
    return {record.id: _user(record) for record in records}


async def list_members(sessions: Sessions, user: User, trip_id: uuid.UUID) -> list[Member]:
    async with sessions() as session:
        await authorize(session, user, trip_id, Action.READ_TRIP)
        rows = await session.execute(
            select(UserRecord, TripMemberRecord.role)
            .join(TripMemberRecord, TripMemberRecord.user_id == UserRecord.id)
            .where(TripMemberRecord.trip_id == trip_id)
            .order_by(UserRecord.display_name, UserRecord.id)
        )
        return [Member(_user(record), Role(role)) for record, role in rows]


def _organizer_is_fixed() -> Problem:
    return Problem(
        409,
        "The organizer of a trip is the person who created it; that cannot be changed.",
        code="organizer_is_fixed",
    )


async def set_member(
    sessions: Sessions, user: User, trip_id: uuid.UUID, email: str, role: Role
) -> Member:
    """Give a user access to the trip, or change the access they have."""
    if role is Role.ORGANIZER:
        raise _organizer_is_fixed()
    async with sessions.begin() as session:
        await authorize(session, user, trip_id, Action.MANAGE_MEMBERS)
        record = await session.scalar(
            select(UserRecord).where(UserRecord.email == email.strip().lower())
        )
        if record is None:
            raise Problem(422, "No user has that email.", code="unknown_user")
        statement = insert(TripMemberRecord).values(trip_id=trip_id, user_id=record.id, role=role)
        # One atomic statement: a concurrent request for the same person cannot fail on the
        # primary key, and the organizer's row is never rewritten.
        changed = await session.scalar(
            statement.on_conflict_do_update(
                index_elements=[TripMemberRecord.trip_id, TripMemberRecord.user_id],
                set_={"role": statement.excluded.role},
                where=TripMemberRecord.role != Role.ORGANIZER,
            ).returning(TripMemberRecord.role)
        )
        if changed is None:
            raise _organizer_is_fixed()
        return Member(_user(record), role)


async def remove_member(
    sessions: Sessions, user: User, trip_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    """Take a user's access away. Their next request to the trip gets a 404."""
    async with sessions.begin() as session:
        await authorize(session, user, trip_id, Action.MANAGE_MEMBERS)
        removed = await session.scalar(
            delete(TripMemberRecord)
            .where(
                TripMemberRecord.trip_id == trip_id,
                TripMemberRecord.user_id == member_id,
                TripMemberRecord.role != Role.ORGANIZER,
            )
            .returning(TripMemberRecord.user_id)
        )
        if removed is not None:
            return
        still_there = await session.scalar(
            select(TripMemberRecord.role).where(
                TripMemberRecord.trip_id == trip_id, TripMemberRecord.user_id == member_id
            )
        )
        if still_there is not None:
            raise _organizer_is_fixed()
        raise Problem(
            404, "That person is not a participant of this trip.", code="member_not_found"
        )
