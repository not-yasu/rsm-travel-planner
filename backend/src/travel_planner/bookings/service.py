"""Booking an itinerary item, and finding out what became of it (US-07, US-08, ADR-0010).

A request records an intent and a job in one transaction and returns. The worker sends it
to the provider with the intent's idempotency key and follows it to a final outcome.
What is not known is stored as ``unknown``: it becomes ``confirmed`` or ``failed`` only
when a provider response says so.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Literal, cast

import structlog
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access, jobs, trips
from travel_planner.access import Action, User
from travel_planner.bookings.models import ACTIVE, FINAL, HOLDING, BookingEventRecord, BookingRecord
from travel_planner.jobs import Retry
from travel_planner.problems import Problem
from travel_planner.provider import Booking as ProviderBooking
from travel_planner.provider import (
    BookingRefusedError,
    Offer,
    OfferNotFoundError,
    ProviderClient,
    ProviderUnavailableError,
)

logger = structlog.get_logger("travel_planner.bookings")

type Sessions = async_sessionmaker[AsyncSession]

Status = Literal[
    "requested",
    "submitting",
    "pending",
    "unknown",
    "confirmed",
    "failed",
    "rejected",
    "needs_confirmation",
]
JOB_KIND = "booking.advance"


@dataclass(frozen=True, slots=True)
class Event:
    at: datetime
    from_status: str | None
    to_status: str
    cause: str


@dataclass(frozen=True, slots=True)
class BookingView:
    id: uuid.UUID
    trip_id: uuid.UUID
    item_id: uuid.UUID
    attempt: int
    client_reference: str
    status: Status
    needs_review: bool
    # The terms the user accepted; for a confirmed booking, what the provider accepted.
    offer: Offer
    accepted_revision: str
    accepted_price: Decimal
    provider_booking_id: str | None
    failure_code: str | None
    failure_message: str | None
    requested_by: User
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    events: list[Event]


class TermsChangedError(Exception):
    """The provider's current terms are not the ones the user reviewed."""

    def __init__(self, current: Offer) -> None:
        super().__init__(f"offer {current.id} is now at revision {current.revision}")
        self.current = current


def _booking_not_found() -> Problem:
    return Problem(404, "There is no such booking in this trip.", code="booking_not_found")


def _item_not_found() -> Problem:
    return Problem(
        404,
        "That item is not in the itinerary; someone may have removed it.",
        code="item_not_found",
    )


def _unavailable(title: str) -> Problem:
    return Problem(
        409,
        f"{title} is no longer available, so it cannot be booked. Nothing was requested.",
        code="offer_unavailable",
    )


class Bookings:
    def __init__(
        self,
        sessions: Sessions,
        provider: ProviderClient,
        *,
        retry_base_seconds: float,
        retry_max_seconds: float,
        reconcile_days: int,
    ) -> None:
        self._sessions = sessions
        self._provider = provider
        self._retry_base = retry_base_seconds
        self._retry_max = retry_max_seconds
        # The provider keeps idempotency keys for at least this long; after it, sending
        # the request again could create a second booking, so it is never sent again.
        self._window = timedelta(days=reconcile_days)

    def handlers(self) -> dict[str, jobs.Handler]:
        async def advance(payload: dict[str, Any]) -> Retry | None:
            return await self.advance(uuid.UUID(payload["booking_id"]))

        return {JOB_KIND: advance}

    # --- Requests from people ---------------------------------------------------------

    async def request(
        self,
        user: User,
        trip_id: uuid.UUID,
        item_id: uuid.UUID,
        *,
        revision: str,
        price: Decimal,
    ) -> tuple[BookingView, bool]:
        """Record the intent to book an item at the terms the user reviewed.

        Returns the booking and whether this call created it: an item with a booking in
        progress or confirmed gets that booking back. Nothing is sent to the provider
        here; the worker does that.

        Raises ``TermsChangedError`` with the current terms when they differ from the
        reviewed ones, and ``ProviderUnavailableError`` when they cannot be checked.
        """
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.REQUEST_BOOKINGS)
            item = await trips.find_item(session, trip_id, item_id)
            if item is None:
                raise _item_not_found()
            existing = await self._holding(session, item_id)
            if existing is not None:
                return await self._view(session, existing), False

        # Outside any transaction: the provider may be slow.
        try:
            offer = await self._provider.get_offer(item.offer_id)
        except OfferNotFoundError:
            raise _unavailable(item.title) from None
        if not offer.available:
            raise _unavailable(offer.title)
        if offer.revision != revision or offer.amount != price:
            raise TermsChangedError(offer)

        async with self._sessions.begin() as session:
            # Access may have been removed while the provider was answering.
            await access.authorize(session, user, trip_id, Action.REQUEST_BOOKINGS)
            # Locks the item's row: requests for the same item are handled one at a time,
            # and the item can no longer be removed or re-quoted.
            if await trips.hold_item(session, trip_id, item_id) is None:
                raise _item_not_found()
            existing = await self._holding(session, item_id)
            if existing is not None:
                return await self._view(session, existing), False
            # What is being booked is what the item shows from now on.
            await trips.accept_terms(session, item_id, offer, user.id)
            earlier = await session.scalar(
                select(func.count()).where(BookingRecord.item_id == item_id)
            )
            attempt = (earlier or 0) + 1
            booking_id = uuid.uuid4()
            await session.execute(
                insert(BookingRecord).values(
                    id=booking_id,
                    trip_id=trip_id,
                    item_id=item_id,
                    offer_id=offer.id,
                    attempt=attempt,
                    client_reference=f"trip-{trip_id}-item-{item_id}-attempt-{attempt}",
                    idempotency_key=uuid.uuid4().hex,
                    accepted_revision=offer.revision,
                    accepted_price=offer.amount,
                    offer=offer.model_dump(mode="json", by_alias=True),
                    requested_by=user.id,
                )
            )
            session.add(
                BookingEventRecord(
                    booking_id=booking_id,
                    from_status=None,
                    to_status="requested",
                    cause=f"{user.display_name} asked to book it at {offer.amount:.2f} USD "
                    f"(revision {offer.revision}).",
                )
            )
            # In the same transaction: the job exists if and only if the intent does.
            await jobs.enqueue(
                session, JOB_KIND, {"booking_id": str(booking_id)}, key=f"booking:{booking_id}"
            )
            await session.flush()
            record = await session.get_one(BookingRecord, booking_id)
            return await self._view(session, record), True

    async def list_for_trip(self, user: User, trip_id: uuid.UUID) -> list[BookingView]:
        """Every booking attempt of the trip, oldest first, whatever its outcome."""
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.READ_TRIP)
            records = list(
                await session.scalars(
                    select(BookingRecord)
                    .where(BookingRecord.trip_id == trip_id)
                    .order_by(BookingRecord.created_at, BookingRecord.id)
                )
            )
            return [await self._view(session, record) for record in records]

    async def get(self, user: User, trip_id: uuid.UUID, booking_id: uuid.UUID) -> BookingView:
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.READ_TRIP)
            return await self._view(session, await self._find(session, trip_id, booking_id))

    async def check(self, user: User, trip_id: uuid.UUID, booking_id: uuid.UUID) -> BookingView:
        """Ask the worker to look at an unresolved booking now. It only reads or replays."""
        async with self._sessions.begin() as session:
            await access.authorize(session, user, trip_id, Action.REQUEST_BOOKINGS)
            record = await self._find(session, trip_id, booking_id)
            if record.status in ACTIVE:
                await jobs.enqueue(
                    session, JOB_KIND, {"booking_id": str(record.id)}, key=f"booking:{record.id}"
                )
            return await self._view(session, record)

    # --- The worker -------------------------------------------------------------------

    async def advance(self, booking_id: uuid.UUID) -> Retry | None:
        """Take one step towards a final outcome. Safe to run any number of times."""
        async with self._sessions.begin() as session:
            record = await session.get(BookingRecord, booking_id, with_for_update=True)
            if record is None or record.status in FINAL:
                return None
            now: datetime = (await session.execute(select(func.now()))).scalar_one()
            in_window = now < record.created_at + self._window
            before = record.status
            if before == "requested":
                # Recorded before the call: if this worker dies during it, the next one
                # knows a request may have been sent.
                await self._move(session, record, "submitting", "The worker picked it up.")
            reference, key = record.client_reference, record.idempotency_key
            offer_id, revision, price = (
                record.offer_id,
                record.accepted_revision,
                record.accepted_price,
            )
            provider_booking_id = record.provider_booking_id

        found: ProviderBooking | None = None
        refused: BookingRefusedError | None = None
        failure: ProviderUnavailableError | None = None
        try:
            if before == "pending" and provider_booking_id is not None:
                found = await self._provider.get_booking(provider_booking_id)
            else:
                if before != "requested":
                    # A request may already have been sent: ask before sending again.
                    found = await self._provider.get_booking_by_reference(reference)
                if found is None and in_window:
                    found = await self._provider.create_booking(
                        idempotency_key=key,
                        client_reference=reference,
                        offer_id=offer_id,
                        expected_revision=revision,
                        expected_price=price,
                    )
        except BookingRefusedError as error:
            refused = error
        except ProviderUnavailableError as error:
            failure = error

        async with self._sessions.begin() as session:
            record = await session.get_one(BookingRecord, booking_id, with_for_update=True)
            if record.status in FINAL:
                return None
            if found is not None:
                return await self._adopt(session, record, found, in_window=in_window)
            if refused is not None:
                return await self._refused(session, record, refused)
            if failure is not None and failure.reason == "rate_limited":
                # A 429 creates nothing and says nothing about earlier attempts.
                return self._later(record, failure, in_window=in_window)
            return await self._unresolved(session, record, failure, in_window=in_window)

    async def _adopt(
        self,
        session: AsyncSession,
        record: BookingRecord,
        found: ProviderBooking,
        *,
        in_window: bool,
    ) -> Retry | None:
        """The provider has the booking: its state is the truth."""
        record.provider_booking_id = found.id
        # What the provider accepted, kept as it was accepted.
        record.offer = found.offer.model_dump(mode="json", by_alias=True)
        record.last_error = None
        if found.status == "confirmed":
            await self._move(
                session, record, "confirmed", f"The provider confirmed booking {found.id}."
            )
            return None
        if found.status == "failed":
            code = found.failure.code if found.failure else "FAILED"
            message = found.failure.message if found.failure else "The provider gave no reason."
            record.failure_code, record.failure_message = code, message
            await self._move(
                session, record, "failed", f"The provider reported it failed: {message}"
            )
            return None
        if record.status != "pending":
            await self._move(
                session,
                record,
                "pending",
                f"The provider accepted it as booking {found.id} and has not decided yet.",
            )
        if not in_window:
            self._give_up(record, "The provider has not decided within the retry window.")
            return None
        record.tries += 1
        return Retry(self._delay(record.tries))

    async def _refused(
        self, session: AsyncSession, record: BookingRecord, refused: BookingRefusedError
    ) -> Retry | None:
        """A 409: this request created no booking."""
        record.failure_code, record.failure_message = refused.code, refused.message
        if refused.code == "OFFER_CHANGED":
            await self._move(
                session,
                record,
                "needs_confirmation",
                "The provider's price or terms changed before it accepted the booking. "
                "Nothing was booked.",
            )
            return None
        if refused.code == "OFFER_UNAVAILABLE":
            await self._move(
                session,
                record,
                "rejected",
                "The provider no longer has the option available. Nothing was booked.",
            )
            return None
        # IDEMPOTENCY_CONFLICT or REFERENCE_CONFLICT: our key or reference is associated
        # with something else. That is a defect, not an outcome; a person has to look.
        logger.error(
            "booking identifiers conflict at the provider",
            booking_id=str(record.id),
            code=refused.code,
        )
        if record.status != "unknown":
            await self._move(
                session,
                record,
                "unknown",
                f"The provider answered {refused.code}; the outcome could not be established.",
            )
        self._give_up(record, f"{refused.code}: {refused.message}")
        return None

    def _later(
        self, record: BookingRecord, failure: ProviderUnavailableError, *, in_window: bool
    ) -> Retry | None:
        record.last_error = failure.reason
        if not in_window:
            self._give_up(record, "The provider kept limiting requests.")
            return None
        record.tries += 1
        return Retry(max(self._delay(record.tries), float(failure.retry_after or 0)))

    async def _unresolved(
        self,
        session: AsyncSession,
        record: BookingRecord,
        failure: ProviderUnavailableError | None,
        *,
        in_window: bool,
    ) -> Retry | None:
        """No answer that settles it. A pending booking stays pending; the rest is unknown."""
        reason = failure.reason if failure else "not found at the provider"
        record.last_error = reason
        if record.status not in {"pending", "unknown"}:
            await self._move(
                session,
                record,
                "unknown",
                f"The request was sent and the provider's answer did not arrive ({reason}). "
                "It may or may not have been booked.",
            )
        if not in_window:
            self._give_up(record, "Automatic checks stopped at the end of the retry window.")
            return None
        record.tries += 1
        return Retry(self._delay(record.tries))

    def _give_up(self, record: BookingRecord, why: str) -> None:
        # The status stays what it is: giving up proves nothing about the outcome.
        record.needs_review = True
        record.last_error = why
        record.updated_at = func.now()
        logger.error("booking needs manual review", booking_id=str(record.id), reason=why)

    def _delay(self, tries: int) -> float:
        return float(min(self._retry_base * 2 ** min(tries - 1, 20), self._retry_max))

    async def _move(
        self, session: AsyncSession, record: BookingRecord, status: Status, cause: str
    ) -> None:
        session.add(
            BookingEventRecord(
                booking_id=record.id, from_status=record.status, to_status=status, cause=cause
            )
        )
        record.status = status
        record.tries = 0
        record.updated_at = func.now()
        if status in FINAL:
            record.resolved_at = func.now()
            if status != "confirmed":
                # Nothing is booked: the item can be changed, removed or tried again.
                await trips.release_item(session, record.item_id)

    # --- Reading ----------------------------------------------------------------------

    async def _holding(self, session: AsyncSession, item_id: uuid.UUID) -> BookingRecord | None:
        record: BookingRecord | None = await session.scalar(
            select(BookingRecord).where(
                BookingRecord.item_id == item_id, BookingRecord.status.in_(HOLDING)
            )
        )
        return record

    async def _find(
        self, session: AsyncSession, trip_id: uuid.UUID, booking_id: uuid.UUID
    ) -> BookingRecord:
        record: BookingRecord | None = await session.scalar(
            select(BookingRecord).where(
                BookingRecord.id == booking_id, BookingRecord.trip_id == trip_id
            )
        )
        if record is None:
            raise _booking_not_found()
        return record

    async def _view(self, session: AsyncSession, record: BookingRecord) -> BookingView:
        await session.refresh(record)
        users = await access.users_by_id(session, [record.requested_by])
        events = await session.scalars(
            select(BookingEventRecord)
            .where(BookingEventRecord.booking_id == record.id)
            .order_by(BookingEventRecord.id)
        )
        return BookingView(
            id=record.id,
            trip_id=record.trip_id,
            item_id=record.item_id,
            attempt=record.attempt,
            client_reference=record.client_reference,
            status=cast(Status, record.status),  # A CHECK constraint holds it.
            needs_review=record.needs_review,
            offer=Offer.model_validate(record.offer),
            accepted_revision=record.accepted_revision,
            accepted_price=record.accepted_price,
            provider_booking_id=record.provider_booking_id,
            failure_code=record.failure_code,
            failure_message=record.failure_message,
            requested_by=users[record.requested_by],
            created_at=record.created_at,
            updated_at=record.updated_at,
            resolved_at=record.resolved_at,
            events=[
                Event(event.at, event.from_status, event.to_status, event.cause) for event in events
            ],
        )
