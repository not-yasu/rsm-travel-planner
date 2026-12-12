"""Use cases for trips. Each runs in one transaction that includes its permission check."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access
from travel_planner.access import Action, Role, User
from travel_planner.problems import Problem
from travel_planner.trips.models import TripRecord

type Sessions = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class Trip:
    """A trip as one participant sees it: ``role`` is theirs."""

    id: uuid.UUID
    name: str
    destinations: list[str]
    start_date: date
    end_date: date
    travelers: int
    budget: Decimal
    version: int
    created_at: datetime
    updated_at: datetime
    updated_by: User
    role: Role


class StaleVersionError(Exception):
    """The trip changed after the caller read it; ``current`` is what it is now."""

    def __init__(self, current: Trip) -> None:
        super().__init__(f"trip {current.id} is at version {current.version}")
        self.current = current


def _trip(record: TripRecord, role: Role, users: dict[uuid.UUID, User]) -> Trip:
    return Trip(
        id=record.id,
        name=record.name,
        destinations=list(record.destinations),
        start_date=record.start_date,
        end_date=record.end_date,
        travelers=record.travelers,
        budget=record.budget,
        version=record.version,
        created_at=record.created_at,
        updated_at=record.updated_at,
        updated_by=users[record.updated_by],
        role=role,
    )


async def _one(session: AsyncSession, record: TripRecord, role: Role) -> Trip:
    return _trip(record, role, await access.users_by_id(session, [record.updated_by]))


async def create_trip(
    sessions: Sessions,
    user: User,
    *,
    name: str,
    destinations: list[str],
    start_date: date,
    end_date: date,
    travelers: int,
    budget: Decimal,
) -> Trip:
    """Create a trip; its creator becomes the organizer in the same transaction."""
    async with sessions.begin() as session:
        record = TripRecord(
            name=name,
            destinations=destinations,
            start_date=start_date,
            end_date=end_date,
            travelers=travelers,
            budget=budget,
            updated_by=user.id,
        )
        session.add(record)
        await session.flush()
        await access.add_organizer(session, record.id, user)
        await session.refresh(record)
        return _trip(record, Role.ORGANIZER, {user.id: user})


async def list_trips(sessions: Sessions, user: User) -> list[Trip]:
    """The trips the user participates in, and no others."""
    async with sessions() as session:
        roles = await access.trip_roles(session, user)
        records = list(
            await session.scalars(
                select(TripRecord)
                .where(TripRecord.id.in_(roles))
                .order_by(TripRecord.start_date, TripRecord.id)
            )
        )
        users = await access.users_by_id(session, (record.updated_by for record in records))
        return [_trip(record, roles[record.id], users) for record in records]


async def get_trip(sessions: Sessions, user: User, trip_id: uuid.UUID) -> Trip:
    async with sessions() as session:
        role = await access.authorize(session, user, trip_id, Action.READ_TRIP)
        record = await session.get_one(TripRecord, trip_id)
        return await _one(session, record, role)


async def update_trip(
    sessions: Sessions,
    user: User,
    trip_id: uuid.UUID,
    *,
    expected_version: int | None,
    changes: dict[str, Any],
) -> Trip:
    """Apply ``changes`` if the trip is still at ``expected_version`` (ADR-0009).

    Raises ``StaleVersionError`` with the current trip when someone else saved first, so
    nothing is overwritten unseen.
    """
    async with sessions.begin() as session:
        # Permissions first: a nonparticipant learns nothing, not even that a version exists.
        role = await access.authorize(session, user, trip_id, Action.EDIT_TRIP)
        if expected_version is None:
            raise Problem(
                428,
                "Send If-Match with the version of the trip you are changing, so a change "
                "someone else saved in the meantime is not overwritten.",
                code="precondition_required",
            )
        record = await session.get_one(TripRecord, trip_id)
        if record.version != expected_version:
            raise StaleVersionError(await _one(session, record, role))
        start = changes.get("start_date", record.start_date)
        end = changes.get("end_date", record.end_date)
        if end < start:
            raise Problem(
                422,
                f"The trip would end ({end}) before it starts ({start}).",
                code="dates_out_of_order",
            )
        # The version in WHERE makes the check and the write one atomic step: of two
        # concurrent writers, the second matches no row once the first commits.
        updated = await session.execute(
            update(TripRecord)
            .where(TripRecord.id == trip_id, TripRecord.version == expected_version)
            .values(
                **changes,
                version=TripRecord.version + 1,
                updated_at=func.now(),
                updated_by=user.id,
            )
            .returning(TripRecord.id)
        )
        saved = updated.scalar_one_or_none() is not None
        await session.refresh(record)
        current = await _one(session, record, role)
        if not saved:
            raise StaleVersionError(current)
        return current
