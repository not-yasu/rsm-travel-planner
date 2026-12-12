"""Searching the provider for a trip, with stored snapshots and reuse (US-03, ADR-0013)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal, cast

from pydantic import TypeAdapter
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_planner import access, trips
from travel_planner.access import Action, User
from travel_planner.problems import Problem
from travel_planner.provider import Category, Offer, ProviderClient, SupplierWarning
from travel_planner.search.models import SearchRecord
from travel_planner.search.ranking import Candidate, rank

type Sessions = async_sessionmaker[AsyncSession]

Outcome = Literal["complete", "partial", "empty"]
# Snapshots older than this are deleted (ADR-0013).
RETENTION = timedelta(hours=24)

_OFFERS = TypeAdapter(list[Offer])
_WARNINGS = TypeAdapter(list[SupplierWarning])


@dataclass(frozen=True, slots=True)
class Query:
    category: Category
    destination: str
    origin: str | None
    starts_on: date
    ends_on: date
    travelers: int

    @property
    def key(self) -> str:
        """Equal for queries the provider treats as the same (places match without case)."""
        return "|".join(
            (
                self.category,
                self.destination.casefold(),
                self.origin.casefold() if self.origin else "",
                self.starts_on.isoformat(),
                self.ends_on.isoformat(),
                str(self.travelers),
            )
        )


@dataclass(frozen=True, slots=True)
class Search:
    """A stored answer of the provider, ranked against the trip as it is at ``as_of``."""

    id: uuid.UUID
    trip_id: uuid.UUID
    query: Query
    outcome: Outcome
    # The suppliers that did not answer, when the outcome is partial.
    warnings: list[SupplierWarning]
    # When the provider says it searched, and when its answer reached us.
    searched_at: datetime
    fetched_at: datetime
    # Until then, the same query for this trip is answered with this search.
    fresh_until: datetime
    as_of: datetime
    candidates: list[Candidate]
    # Offers the provider returned marked as unavailable; they are not candidates.
    unavailable: int
    # Budget minus the itinerary's estimated total; negative when it is over budget.
    remaining_budget: Decimal


def _search_not_found() -> Problem:
    return Problem(
        404,
        "There is no such search, or it belongs to a trip you do not participate in. "
        "Searches are kept for 24 hours.",
        code="search_not_found",
    )


def _retrieve(task: asyncio.Task[uuid.UUID]) -> None:
    # Every waiter may have gone away; a failure must still count as retrieved.
    if not task.cancelled():
        task.exception()


class Searches:
    """The search use cases. One instance per API process: it holds the calls in flight."""

    def __init__(self, sessions: Sessions, provider: ProviderClient, *, ttl_seconds: int) -> None:
        self._sessions = sessions
        self._provider = provider
        self._ttl = timedelta(seconds=ttl_seconds)
        # Identical searches arriving together wait for one provider call. Per process:
        # with several API replicas each may call once, then all reuse the stored answer.
        self._in_flight: dict[tuple[uuid.UUID, str], asyncio.Task[uuid.UUID]] = {}

    async def search(
        self,
        user: User,
        trip_id: uuid.UUID,
        *,
        category: Category,
        destination: str | None = None,
        origin: str | None = None,
        starts_on: date | None = None,
        ends_on: date | None = None,
        travelers: int | None = None,
    ) -> tuple[Search, bool]:
        """Search, or reuse this trip's fresh answer to the same query.

        Whatever is not given comes from the trip: its first destination, its dates and
        its party size. Returns the search and whether it was reused.

        Raises ``ProviderUnavailableError`` when no supplier answered, and
        ``RequestRejectedError`` when the provider refuses the query.
        """
        async with self._sessions() as session:
            await access.authorize(session, user, trip_id, Action.SEARCH)
        trip = await trips.get_trip(self._sessions, user, trip_id)
        query = Query(
            category=category,
            destination=destination or trip.destinations[0],
            origin=origin,
            starts_on=starts_on or trip.start_date,
            ends_on=ends_on or trip.end_date,
            travelers=travelers or trip.travelers,
        )
        if query.ends_on < query.starts_on:
            raise Problem(
                422,
                f"The search would end ({query.ends_on}) before it starts ({query.starts_on}).",
                code="dates_out_of_order",
            )
        if query.category == "transport" and query.origin is None:
            raise Problem(
                422,
                "A transport search needs an origin: where the journey starts.",
                code="origin_required",
            )

        record = await self._fresh(trip_id, query)
        reused = record is not None
        if record is None:
            key = (trip_id, query.key)
            call = self._in_flight.get(key)
            if call is None:
                call = asyncio.create_task(self._fetch(user, trip_id, query))
                self._in_flight[key] = call
                call.add_done_callback(lambda _: self._in_flight.pop(key, None))
                call.add_done_callback(_retrieve)
            else:
                reused = True
            # Shielded: one caller going away must not cancel the call others wait for.
            record_id = await asyncio.shield(call)
            async with self._sessions() as session:
                record = await session.get_one(SearchRecord, record_id)
        return await self._ranked(user, record), reused

    async def get(self, user: User, search_id: uuid.UUID) -> Search:
        """A stored search, ranked against the trip as it is now."""
        async with self._sessions() as session:
            record = await session.get(SearchRecord, search_id)
            if record is None:
                raise _search_not_found()
            try:
                await access.authorize(session, user, record.trip_id, Action.SEARCH)
            except Problem as problem:
                # A search id reveals nothing to someone outside its trip.
                raise _search_not_found() from problem
        return await self._ranked(user, record)

    async def _fresh(self, trip_id: uuid.UUID, query: Query) -> SearchRecord | None:
        async with self._sessions() as session:
            record: SearchRecord | None = await session.scalar(
                select(SearchRecord)
                .where(
                    SearchRecord.trip_id == trip_id,
                    SearchRecord.query_key == query.key,
                    # A partial answer is not reused: asking again may reach the
                    # suppliers that failed.
                    SearchRecord.partial.is_(False),
                    # The database clock: every replica judges freshness the same way.
                    SearchRecord.fetched_at > func.now() - self._ttl,
                )
                .order_by(SearchRecord.fetched_at.desc())
                .limit(1)
            )
            return record

    async def _fetch(self, user: User, trip_id: uuid.UUID, query: Query) -> uuid.UUID:
        """Ask the provider and store its answer. No transaction is open during the call."""
        result = await self._provider.search(
            category=query.category,
            destination=query.destination,
            origin=query.origin,
            starts_on=query.starts_on,
            ends_on=query.ends_on,
            travelers=query.travelers,
        )
        async with self._sessions.begin() as session:
            await session.execute(
                delete(SearchRecord).where(SearchRecord.fetched_at < func.now() - RETENTION)
            )
            record = SearchRecord(
                trip_id=trip_id,
                query_key=query.key,
                category=query.category,
                destination=query.destination,
                origin=query.origin,
                starts_on=query.starts_on,
                ends_on=query.ends_on,
                travelers=query.travelers,
                offers=_OFFERS.dump_python(list(result.offers), mode="json", by_alias=True),
                partial=result.partial,
                warnings=_WARNINGS.dump_python(list(result.warnings), mode="json", by_alias=True),
                searched_at=result.searched_at,
                created_by=user.id,
            )
            session.add(record)
            await session.flush()
            return record.id

    async def _ranked(self, user: User, record: SearchRecord) -> Search:
        # Reads the itinerary as this user: each caller's access is checked here, also
        # for a search that someone else's request fetched.
        itinerary = await trips.get_itinerary(self._sessions, user, record.trip_id)
        remaining = itinerary.budget - itinerary.estimated_total
        candidates, unavailable = rank(
            _OFFERS.validate_python(record.offers),
            items=[view.item for view in itinerary.items],
            remaining_budget=remaining,
            now=itinerary.as_of,
        )
        outcome: Outcome = "partial" if record.partial else "complete" if candidates else "empty"
        return Search(
            id=record.id,
            trip_id=record.trip_id,
            query=Query(
                category=cast(Category, record.category),
                destination=record.destination,
                origin=record.origin,
                starts_on=record.starts_on,
                ends_on=record.ends_on,
                travelers=record.travelers,
            ),
            outcome=outcome,
            warnings=_WARNINGS.validate_python(record.warnings),
            searched_at=record.searched_at,
            fetched_at=record.fetched_at,
            fresh_until=record.fetched_at + self._ttl,
            as_of=itinerary.as_of,
            candidates=candidates,
            unavailable=unavailable,
            remaining_budget=remaining,
        )
