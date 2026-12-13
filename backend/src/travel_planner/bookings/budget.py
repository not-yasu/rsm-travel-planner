"""What a trip costs, split by how certain each amount is (US-05, ADR-0012, ADR-0032).

Every itinerary item counts once, in one of three groups:

- ``confirmed``: a booking of it is confirmed; the amount is the price the provider
  accepted, which later provider prices never change;
- ``in_progress``: a booking of it is requested, pending or unknown; the amount is the
  price the user accepted, not confirmed;
- ``estimate``: nothing of it is booked; the amount is the item's last quote.

The budget is compared with the sum of the three, so an unresolved booking is never
left out of what may be spent.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access, trips
from travel_planner.access import Action, User
from travel_planner.bookings.models import ACTIVE, HOLDING, BookingRecord
from travel_planner.money import percent, split

type Sessions = async_sessionmaker[AsyncSession]

LineStatus = Literal["confirmed", "in_progress", "estimate"]

RULES = (
    "Amounts are USD. Each price covers the whole option for all its travelers; nothing is "
    "multiplied by nights or travelers.",
    "Totals are exact sums of the item amounts and are never rounded.",
    "Confirmed amounts are the prices the provider accepted; later provider prices do not "
    "change them.",
    "Amounts of bookings in progress are the prices the travelers accepted; they are not "
    "confirmed until the provider confirms them.",
    "The budget is compared with confirmed, in-progress and estimated amounts together.",
    "The share per traveler splits that total among the trip's travelers: every share gets "
    "the same whole cents and the cents left over go one each to the first shares, so the "
    "shares add up to the total exactly.",
    "The percentage of the budget is rounded once, to hundredths, with halves rounded up.",
)


@dataclass(frozen=True, slots=True)
class Line:
    item: trips.Item
    status: LineStatus
    amount: Decimal
    booking_id: uuid.UUID | None
    booking_status: str | None
    needs_review: bool
    # An estimate whose quote is past its validity: the price may have changed.
    quote_expired: bool


@dataclass(frozen=True, slots=True)
class Budget:
    trip_id: uuid.UUID
    as_of: datetime
    budget: Decimal
    travelers: int
    lines: list[Line]

    def total(self, status: LineStatus | None = None) -> Decimal:
        return sum(
            (line.amount for line in self.lines if status in (None, line.status)), Decimal(0)
        )

    @property
    def remaining(self) -> Decimal:
        """Negative when the total is over the budget."""
        return self.budget - self.total()

    @property
    def used_percent(self) -> Decimal:
        return percent(self.total(), self.budget)

    @property
    def per_traveler(self) -> list[Decimal]:
        return split(self.total(), self.travelers)


def line(item: trips.Item, booking: BookingRecord | None, now: datetime) -> Line:
    """The amount an item counts for, given the booking that holds it, if any."""
    if booking is None:
        return Line(
            item=item,
            status="estimate",
            amount=item.price,
            booking_id=None,
            booking_status=None,
            needs_review=False,
            quote_expired=item.valid_until <= now,
        )
    return Line(
        item=item,
        status="in_progress" if booking.status in ACTIVE else "confirmed",
        amount=booking.accepted_price,
        booking_id=booking.id,
        booking_status=booking.status,
        needs_review=booking.needs_review,
        quote_expired=False,
    )


@dataclass(frozen=True, slots=True)
class Attempt:
    """One booking attempt as it stands, for summaries of the trip."""

    item_id: uuid.UUID
    title: str
    attempt: int
    status: str
    client_reference: str
    provider_booking_id: str | None
    accepted_price: Decimal
    failure_message: str | None
    needs_review: bool
    created_at: datetime


async def budget_in(session: AsyncSession, plan: trips.Plan) -> Budget:
    """The costs of a trip read in the caller's transaction; it has authorized the reader.

    Open that transaction with ``consistent_reads`` so the items in ``plan`` and the
    bookings read here describe the same moment.
    """
    holding = {
        booking.item_id: booking
        for booking in await session.scalars(
            select(BookingRecord).where(
                BookingRecord.trip_id == plan.trip_id, BookingRecord.status.in_(HOLDING)
            )
        )
    }
    now: datetime = (await session.execute(select(func.now()))).scalar_one()
    return Budget(
        trip_id=plan.trip_id,
        as_of=now,
        budget=plan.budget,
        travelers=plan.travelers,
        lines=[line(item, holding.get(item.id), now) for item in plan.items],
    )


async def attempts_in(session: AsyncSession, trip_id: uuid.UUID) -> list[Attempt]:
    """Every booking attempt of the trip, oldest first, in the caller's transaction."""
    records = await session.scalars(
        select(BookingRecord)
        .where(BookingRecord.trip_id == trip_id)
        .order_by(BookingRecord.created_at, BookingRecord.id)
    )
    return [
        Attempt(
            item_id=record.item_id,
            title=str(record.offer.get("title", record.offer_id)),
            attempt=record.attempt,
            status=record.status,
            client_reference=record.client_reference,
            provider_booking_id=record.provider_booking_id,
            accepted_price=record.accepted_price,
            failure_message=record.failure_message,
            needs_review=record.needs_review,
            created_at=record.created_at,
        )
        for record in records
    ]


async def consistent_reads(session: AsyncSession) -> None:
    """Make every read of the session's transaction see the same snapshot.

    Items and bookings are then read as of one moment: a booking confirmed in between
    can neither be counted twice nor missed. Read-only use cannot fail to serialize.
    """
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})


async def get_budget(sessions: Sessions, user: User, trip_id: uuid.UUID) -> Budget:
    """The trip's costs as of one consistent moment."""
    async with sessions() as session:
        await consistent_reads(session)
        await access.authorize(session, user, trip_id, Action.READ_TRIP)
        return await budget_in(session, await trips.plan(session, trip_id))
