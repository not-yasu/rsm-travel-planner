"""Use cases for itinerary items (US-04, US-06; ADR-0009, ADR-0013, ADR-0029).

An item is a provider offer the group selected, with a copy of the terms the provider
quoted. The provider is never called while a database transaction is open: a slow
provider must not hold a connection or a row lock.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import cast

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access
from travel_planner.access import Action, User
from travel_planner.problems import Problem
from travel_planner.provider import Offer, OfferNotFoundError, ProviderClient
from travel_planner.trips import itinerary
from travel_planner.trips.itinerary import Category, Item, Warning
from travel_planner.trips.models import ItineraryItemRecord, TripRecord

type Sessions = async_sessionmaker[AsyncSession]


@dataclass(frozen=True, slots=True)
class ItemView:
    item: Item
    updated_by: User


@dataclass(frozen=True, slots=True)
class Plan:
    """A trip's details and items as of the caller's transaction: what its costs and
    documents are computed from."""

    trip_id: uuid.UUID
    name: str
    destinations: list[str]
    start_date: date
    end_date: date
    travelers: int
    budget: Decimal
    # The version of the trip's own details; items have their own versions.
    version: int
    items: list[Item]


@dataclass(frozen=True, slots=True)
class Itinerary:
    trip_id: uuid.UUID
    # The instant the warnings were computed for; expiry depends on it.
    as_of: datetime
    items: list[ItemView]
    warnings: list[Warning]
    estimated_total: Decimal
    budget: Decimal


class StaleItemError(Exception):
    """The item changed after the caller read it; ``current`` is what it is now."""

    def __init__(self, current: ItemView) -> None:
        super().__init__(f"item {current.item.id} is at version {current.item.version}")
        self.current = current


def _local(instant: datetime, offset_minutes: int) -> datetime:
    return instant.astimezone(timezone(timedelta(minutes=offset_minutes)))


def _offset_minutes(instant: datetime) -> int:
    offset = instant.utcoffset()
    return int(offset.total_seconds() // 60) if offset is not None else 0


def _item(record: ItineraryItemRecord) -> Item:
    return Item(
        id=record.id,
        offer_id=record.offer_id,
        provider_id=record.provider_id,
        category=cast(Category, record.category),  # A CHECK constraint holds it.
        title=record.title,
        description=record.description,
        destination=record.destination,
        origin=record.origin,
        starts_at=_local(record.starts_at, record.starts_utc_offset),
        ends_at=_local(record.ends_at, record.ends_utc_offset),
        travelers=record.travelers,
        price=record.price,
        revision=record.revision,
        available=record.available,
        valid_until=record.valid_until,
        restrictions=tuple(record.restrictions),
        quoted_at=record.quoted_at,
        position=record.position,
        version=record.version,
        updated_at=record.updated_at,
        updated_by=record.updated_by,
        held=record.held,
    )


def _terms(offer: Offer) -> dict[str, object]:
    """The columns that copy what the provider quoted."""
    return {
        "provider_id": offer.provider_id,
        "category": offer.category,
        "title": offer.title,
        "description": offer.description,
        "destination": offer.destination,
        "origin": offer.origin,
        "starts_at": offer.starts_at,
        "starts_utc_offset": _offset_minutes(offer.starts_at),
        "ends_at": offer.ends_at,
        "ends_utc_offset": _offset_minutes(offer.ends_at),
        "travelers": offer.travelers,
        "price": offer.amount,
        "revision": offer.revision,
        "available": offer.available,
        "valid_until": offer.valid_until,
        "restrictions": list(offer.restrictions),
    }


async def _views(session: AsyncSession, records: list[ItineraryItemRecord]) -> list[ItemView]:
    users = await access.users_by_id(session, (record.updated_by for record in records))
    return [ItemView(_item(record), users[record.updated_by]) for record in records]


async def _view(session: AsyncSession, record: ItineraryItemRecord) -> ItemView:
    return (await _views(session, [record]))[0]


async def _find(
    session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID
) -> ItineraryItemRecord | None:
    record: ItineraryItemRecord | None = await session.scalar(
        select(ItineraryItemRecord)
        .where(ItineraryItemRecord.id == item_id, ItineraryItemRecord.trip_id == trip_id)
        .execution_options(populate_existing=True)
    )
    return record


def _item_not_found() -> Problem:
    return Problem(
        404,
        "That item is not in the itinerary; someone may have removed it.",
        code="item_not_found",
    )


def _held() -> Problem:
    return Problem(
        409,
        "This item has a booking in progress or confirmed, so it cannot be removed or "
        "re-quoted. See the trip's bookings.",
        code="item_booked",
    )


async def find_item(session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID) -> Item | None:
    """The item, in the caller's transaction; None if the trip has no such item."""
    record = await _find(session, trip_id, item_id)
    return None if record is None else _item(record)


async def hold_item(session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID) -> Item | None:
    """Mark the item as having a booking, in the caller's transaction.

    Locks its row until that transaction ends, so two bookings of one item are decided
    one after the other, and a removal waiting on the row then finds it held.
    """
    record: ItineraryItemRecord | None = await session.scalar(
        select(ItineraryItemRecord)
        .where(ItineraryItemRecord.id == item_id, ItineraryItemRecord.trip_id == trip_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if record is None:
        return None
    record.held = True
    return _item(record)


async def accept_terms(
    session: AsyncSession, item_id: uuid.UUID, offer: Offer, by: uuid.UUID
) -> None:
    """Make the item's terms the ones a booking of it accepted, in the caller's transaction.

    A person may accept terms the provider changed after the item was quoted. The item
    then shows what is being booked, so the itinerary and the budget agree (ADR-0032).
    Called while ``hold_item`` holds the row; nothing changes if the terms are the same.
    """
    await session.execute(
        update(ItineraryItemRecord)
        .where(
            ItineraryItemRecord.id == item_id,
            or_(
                ItineraryItemRecord.revision != offer.revision,
                ItineraryItemRecord.price != offer.amount,
            ),
        )
        .values(
            **_terms(offer),
            quoted_at=func.now(),
            version=ItineraryItemRecord.version + 1,
            updated_at=func.now(),
            updated_by=by,
        )
    )


async def plan(session: AsyncSession, trip_id: uuid.UUID) -> Plan:
    """The trip's details and items; the caller has authorized the reader."""
    trip = await session.get_one(TripRecord, trip_id)
    records = await _records(session, trip_id)
    return Plan(
        trip_id=trip.id,
        name=trip.name,
        destinations=list(trip.destinations),
        start_date=trip.start_date,
        end_date=trip.end_date,
        travelers=trip.travelers,
        budget=trip.budget,
        version=trip.version,
        items=[_item(record) for record in records],
    )


async def _records(session: AsyncSession, trip_id: uuid.UUID) -> list[ItineraryItemRecord]:
    return list(
        await session.scalars(
            select(ItineraryItemRecord)
            .where(ItineraryItemRecord.trip_id == trip_id)
            .order_by(ItineraryItemRecord.position, ItineraryItemRecord.id)
        )
    )


async def release_item(session: AsyncSession, item_id: uuid.UUID) -> None:
    """Undo ``hold_item``: nothing is booked. A removed item is ignored."""
    await session.execute(
        update(ItineraryItemRecord).where(ItineraryItemRecord.id == item_id).values(held=False)
    )


def _precondition_required() -> Problem:
    return Problem(
        428,
        "Send If-Match with the version of the item you are changing, so a change someone "
        "else saved in the meantime is not overwritten.",
        code="precondition_required",
    )


async def _checked(
    session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID, expected_version: int | None
) -> ItineraryItemRecord:
    """The item, if it exists and is still at the version the caller read."""
    if expected_version is None:
        raise _precondition_required()
    record = await _find(session, trip_id, item_id)
    if record is None:
        raise _item_not_found()
    if record.version != expected_version:
        raise StaleItemError(await _view(session, record))
    return record


async def _lost_the_race(
    session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID
) -> Exception:
    """Why a conditional write matched no row: the item is gone, or it changed."""
    record = await _find(session, trip_id, item_id)
    return _item_not_found() if record is None else StaleItemError(await _view(session, record))


async def get_itinerary(sessions: Sessions, user: User, trip_id: uuid.UUID) -> Itinerary:
    """The items in order, with warnings and totals computed now from what is stored."""
    async with sessions() as session:
        await access.authorize(session, user, trip_id, Action.READ_TRIP)
        trip = await session.get_one(TripRecord, trip_id)
        records = await _records(session, trip_id)
        # The database clock: every replica judges expiry the same way.
        now = (await session.execute(select(func.now()))).scalar_one()
        views = await _views(session, records)
        items = [view.item for view in views]
        return Itinerary(
            trip_id=trip_id,
            as_of=now,
            items=views,
            warnings=itinerary.warnings(
                items,
                start_date=trip.start_date,
                end_date=trip.end_date,
                budget=trip.budget,
                now=now,
            ),
            estimated_total=itinerary.estimated_total(items),
            budget=trip.budget,
        )


async def _existing(
    session: AsyncSession, trip_id: uuid.UUID, offer_id: str
) -> ItineraryItemRecord | None:
    record: ItineraryItemRecord | None = await session.scalar(
        select(ItineraryItemRecord).where(
            ItineraryItemRecord.trip_id == trip_id, ItineraryItemRecord.offer_id == offer_id
        )
    )
    return record


async def add_item(
    sessions: Sessions, provider: ProviderClient, user: User, trip_id: uuid.UUID, offer_id: str
) -> tuple[ItemView, bool]:
    """Add an offer to the end of the itinerary, with the provider's current terms.

    Returns the item and whether this call created it. An offer is in an itinerary at
    most once, so repeating the request, or two editors adding the same offer at once,
    yields the same single item. Concurrent additions never conflict (ADR-0009).
    """
    async with sessions() as session:
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        existing = await _existing(session, trip_id, offer_id)
        if existing is not None:
            return await _view(session, existing), False

    try:
        offer = await provider.get_offer(offer_id)
    except OfferNotFoundError:
        raise Problem(
            422, "The provider has no offer with that id.", code="unknown_offer"
        ) from None
    if not offer.available:
        raise Problem(
            409,
            f"{offer.title} is not available any more, so it was not added.",
            code="offer_unavailable",
        )

    async with sessions.begin() as session:
        # Again: access may have been removed while the provider was answering.
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        last = (
            select(func.coalesce(func.max(ItineraryItemRecord.position), 0) + 1)
            .where(ItineraryItemRecord.trip_id == trip_id)
            .scalar_subquery()
        )
        created_id = await session.scalar(
            insert(ItineraryItemRecord)
            .values(
                id=uuid.uuid4(),
                trip_id=trip_id,
                offer_id=offer.id,
                position=last,
                updated_by=user.id,
                **_terms(offer),
            )
            .on_conflict_do_nothing(
                index_elements=[ItineraryItemRecord.trip_id, ItineraryItemRecord.offer_id]
            )
            .returning(ItineraryItemRecord.id)
        )
        record = await _existing(session, trip_id, offer.id)
        if record is None:  # Removed again by someone else in the same instant.
            raise _item_not_found()
        return await _view(session, record), created_id is not None


async def move_item(
    sessions: Sessions,
    user: User,
    trip_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    expected_version: int | None,
    after: uuid.UUID | None,
) -> ItemView:
    """Place the item right after another one, or first when ``after`` is ``None``.

    Only the moved item is written: it takes a position between its new neighbours.
    """
    async with sessions.begin() as session:
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        await _checked(session, trip_id, item_id, expected_version)
        if after == item_id:
            raise Problem(422, "An item cannot be placed after itself.", code="invalid_move")
        others = ItineraryItemRecord.trip_id == trip_id, ItineraryItemRecord.id != item_id
        anchor: Decimal | None = None
        if after is not None:
            anchor = await session.scalar(
                select(ItineraryItemRecord.position).where(*others, ItineraryItemRecord.id == after)
            )
            if anchor is None:
                raise Problem(
                    422,
                    "The item to place it after is not in the itinerary; someone may have "
                    "removed it. Reload the itinerary and try again.",
                    code="unknown_anchor",
                )
        following = select(func.min(ItineraryItemRecord.position)).where(*others)
        if anchor is not None:
            following = following.where(ItineraryItemRecord.position > anchor)
        position = itinerary.position_between(anchor, await session.scalar(following))
        moved = await session.scalar(
            update(ItineraryItemRecord)
            .where(
                ItineraryItemRecord.id == item_id,
                ItineraryItemRecord.trip_id == trip_id,
                ItineraryItemRecord.version == expected_version,
            )
            .values(
                position=position,
                version=ItineraryItemRecord.version + 1,
                updated_at=func.now(),
                updated_by=user.id,
            )
            .returning(ItineraryItemRecord.id)
        )
        if moved is None:
            raise await _lost_the_race(session, trip_id, item_id)
        record = await _find(session, trip_id, item_id)
        if record is None:
            raise _item_not_found()
        return await _view(session, record)


async def remove_item(
    sessions: Sessions,
    user: User,
    trip_id: uuid.UUID,
    item_id: uuid.UUID,
    *,
    expected_version: int | None,
) -> None:
    """Remove the item, if it is still the version the caller saw."""
    async with sessions.begin() as session:
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        await _checked(session, trip_id, item_id, expected_version)
        removed = await session.scalar(
            delete(ItineraryItemRecord)
            .where(
                ItineraryItemRecord.id == item_id,
                ItineraryItemRecord.trip_id == trip_id,
                ItineraryItemRecord.version == expected_version,
                # Checked in the statement itself: a booking requested at the same
                # moment either sees the item gone or stops this.
                ItineraryItemRecord.held.is_(False),
            )
            .returning(ItineraryItemRecord.id)
        )
        if removed is None:
            current = await _find(session, trip_id, item_id)
            if current is not None and current.held and current.version == expected_version:
                raise _held()
            raise await _lost_the_race(session, trip_id, item_id)


# What a person would call a change of terms; the revision alone also changes when only
# the validity deadline moves.
_COMPARED = ("price", "starts_at", "ends_at", "travelers", "available")


async def refresh_item(
    sessions: Sessions, provider: ProviderClient, user: User, trip_id: uuid.UUID, item_id: uuid.UUID
) -> tuple[ItemView, list[str]]:
    """Replace the item's terms with the provider's current ones.

    Returns the item and which terms changed. It needs no ``If-Match``: it writes what
    the provider says now, not something a person chose from a possibly stale screen.
    An offer the provider no longer knows is kept and marked unavailable.
    """
    async with sessions() as session:
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        record = await _find(session, trip_id, item_id)
        if record is None:
            raise _item_not_found()
        if record.held:
            raise _held()
        before = _item(record)

    try:
        offer = await provider.get_offer(before.offer_id)
        terms = _terms(offer)
    except OfferNotFoundError:
        terms = {"available": False}

    async with sessions.begin() as session:
        await access.authorize(session, user, trip_id, Action.EDIT_ITINERARY)
        refreshed = await session.scalar(
            update(ItineraryItemRecord)
            .where(
                ItineraryItemRecord.id == item_id,
                ItineraryItemRecord.trip_id == trip_id,
                ItineraryItemRecord.held.is_(False),
            )
            .values(
                **terms,
                quoted_at=func.now(),
                version=ItineraryItemRecord.version + 1,
                updated_at=func.now(),
                updated_by=user.id,
            )
            .returning(ItineraryItemRecord.id)
        )
        record = await _find(session, trip_id, item_id)
        if record is None:
            raise _item_not_found()
        if refreshed is None:
            raise _held()
        view = await _view(session, record)
        changed = [name for name in _COMPARED if getattr(view.item, name) != getattr(before, name)]
        return view, changed
