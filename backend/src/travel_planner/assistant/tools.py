"""The MCP server: read-only tools over trips, budgets, searches and bookings (US-12).

Every tool acts as the user named by the bearer token and goes through the same use cases
and permission checks as the REST API: a trip id alone grants nothing. Nothing here can
change an itinerary or request a booking (ADR-0018, ADR-0034):

- the tool list is fixed and a test compares it with ``TOOL_NAMES``;
- every tool except ``search_offers`` reads through connections on which PostgreSQL
  rejects writes; a search stores the provider's answer as a snapshot, which is all it
  writes, through the search use case itself.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette

from travel_planner import access, bookings, search, trips
from travel_planner.access import Action, User
from travel_planner.assistant.tokens import Tokens
from travel_planner.money import format_amount
from travel_planner.problems import Problem
from travel_planner.provider import (
    Category,
    Offer,
    OfferNotFoundError,
    ProviderClient,
    ProviderUnavailableError,
    RequestRejectedError,
)

type Sessions = async_sessionmaker[AsyncSession]

TOOL_NAMES = frozenset(
    {
        "list_my_trips",
        "get_trip",
        "get_budget",
        "search_offers",
        "get_offer",
        "get_booking_statuses",
    }
)
# Never sent anywhere: the MCP SDK requires URLs for its resource-server metadata.
_SERVER_URL = "http://travel-planner.internal/mcp"
_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

TripId = Annotated[uuid.UUID, Field(description="The trip's id, as list_my_trips gives it.")]


@dataclass(frozen=True, slots=True)
class Readers:
    """What the tools read through. ``sessions`` must be a read-only pool."""

    sessions: Sessions
    searches: search.Searches
    provider: ProviderClient


class _Verifier:
    def __init__(self, tokens: Tokens) -> None:
        self._tokens = tokens

    async def verify_token(self, token: str) -> AccessToken | None:
        user_id = self._tokens.verify(token)
        if user_id is None:
            return None
        return AccessToken(
            token=token, client_id="assistant", scopes=["read"], subject=str(user_id)
        )


@contextmanager
def _reported() -> Iterator[None]:
    """Expected failures become tool errors the model reads; anything else stays a crash,
    which the SDK reports without its details."""
    try:
        yield
    except Problem as problem:
        raise ToolError(f"{problem.detail or problem.title} (code: {problem.code})") from problem
    except ProviderUnavailableError as error:
        raise ToolError(
            f"The travel provider did not answer ({error.reason}); nothing was retrieved. "
            "It may answer if asked again later."
        ) from error
    except RequestRejectedError as error:
        raise ToolError(f"The travel provider refused the request: {error.message}") from error
    except OfferNotFoundError as error:
        raise ToolError(f"The travel provider has no offer with the id {error}.") from error


# What the tools return. Amounts are USD decimal strings; datetimes carry their offsets.


class TripSummary(BaseModel):
    id: uuid.UUID
    name: str
    destinations: list[str]
    start_date: date
    end_date: date
    travelers: int
    budget_usd: str
    your_role: str


class TripList(BaseModel):
    trips: list[TripSummary]


class ItemOut(BaseModel):
    id: uuid.UUID
    category: str
    title: str
    description: str
    origin: str | None
    destination: str
    starts_at: datetime
    ends_at: datetime
    travelers: int
    estimated_price_usd: str = Field(
        description="The provider's quote when the item was added or refreshed: an estimate, "
        "not a confirmed price."
    )
    quote_valid_until: datetime
    available_when_quoted: bool
    restrictions: list[str]
    booking_in_progress_or_confirmed: bool


class WarningOut(BaseModel):
    code: str
    message: str
    item_ids: list[uuid.UUID]


class TripDetails(BaseModel):
    trip: TripSummary
    as_of: datetime
    items: list[ItemOut]
    warnings: list[WarningOut]
    estimated_total_usd: str
    remaining_budget_usd: str = Field(description="Negative when the plan is over budget.")


class BudgetLineOut(BaseModel):
    item_id: uuid.UUID
    title: str
    status: Literal["confirmed", "in_progress", "estimate"]
    amount_usd: str
    quote_expired: bool
    needs_review: bool


class BudgetOut(BaseModel):
    as_of: datetime
    budget_usd: str
    lines: list[BudgetLineOut]
    confirmed_usd: str
    in_progress_usd: str
    estimated_usd: str
    total_usd: str
    remaining_usd: str = Field(description="Negative when the total is over the budget.")
    used_percent: str
    per_traveler_usd: list[str]
    rules: list[str]


class OfferOut(BaseModel):
    offer_id: str
    category: str
    title: str
    description: str
    origin: str | None
    destination: str
    starts_at: datetime
    ends_at: datetime
    travelers: int
    price_usd: str = Field(description="A quote for all travelers; not reserved or guaranteed.")
    available: bool
    quote_valid_until: datetime
    restrictions: list[str]

    @classmethod
    def of(cls, offer: Offer) -> OfferOut:
        return cls(
            offer_id=offer.id,
            category=offer.category,
            title=offer.title,
            description=offer.description,
            origin=offer.origin,
            destination=offer.destination,
            starts_at=offer.starts_at,
            ends_at=offer.ends_at,
            travelers=offer.travelers,
            price_usd=format_amount(offer.amount),
            available=offer.available,
            quote_valid_until=offer.valid_until,
            restrictions=list(offer.restrictions),
        )


class CandidateOut(BaseModel):
    offer: OfferOut
    quote_expired: bool
    already_in_itinerary: bool
    fits_remaining_budget: bool
    conflicts_with_item_ids: list[uuid.UUID]
    reasons: list[str]


class SupplierWarningOut(BaseModel):
    supplier: str
    code: str
    message: str


class SearchOut(BaseModel):
    search_id: uuid.UUID
    outcome: Literal["complete", "partial", "empty"] = Field(
        description="partial: some suppliers did not answer; empty: nobody offered anything."
    )
    category: str
    destination: str
    origin: str | None
    starts_on: date
    ends_on: date
    travelers: int
    searched_at: datetime
    candidates: list[CandidateOut] = Field(description="Best fit first.")
    unavailable_offers_left_out: int
    supplier_warnings: list[SupplierWarningOut]
    remaining_budget_usd: str
    note: str = (
        "Search results are quotes. Nothing is reserved, and prices can change until a "
        "booking is accepted."
    )


class AttemptOut(BaseModel):
    item_id: uuid.UUID
    title: str
    attempt: int
    status: str
    accepted_price_usd: str
    needs_review: bool
    failure_message: str | None
    requested_at: datetime


class BookingStatuses(BaseModel):
    attempts: list[AttemptOut]
    meaning: dict[str, str] = Field(
        default={
            "requested": "accepted by the app, not yet sent to the provider",
            "submitting": "being sent to the provider",
            "pending": "the provider accepted the request and has not decided yet",
            "unknown": "no answer was received; the app keeps checking and retrying",
            "confirmed": "the provider confirmed the booking",
            "failed": "the provider declined the booking",
            "rejected": "the provider refused the request; no booking exists",
            "needs_confirmation": "the terms changed; a person must accept the new terms",
        }
    )


def _summary(trip: trips.Trip) -> TripSummary:
    return TripSummary(
        id=trip.id,
        name=trip.name,
        destinations=trip.destinations,
        start_date=trip.start_date,
        end_date=trip.end_date,
        travelers=trip.travelers,
        budget_usd=format_amount(trip.budget),
        your_role=trip.role.value,
    )


def build_server(readers: Callable[[], Readers], tokens: Tokens) -> MCPServer:
    """The MCP server. ``readers`` is called per tool call: the pools open at startup."""
    server = MCPServer(
        "travel-planner",
        instructions="Read-only access to the trips the signed-in user participates in.",
        token_verifier=_Verifier(tokens),
        auth=AuthSettings(
            issuer_url=_SERVER_URL,
            resource_server_url=_SERVER_URL,
            # Tokens are ours and say who they are for; _Verifier checks the audience.
            validate_token_resource=False,
            required_scopes=["read"],
        ),
        log_level="WARNING",
    )

    async def acting_user() -> User:
        token = get_access_token()
        user_id = uuid.UUID(token.subject) if token and token.subject else None
        if user_id is not None:
            async with readers().sessions() as session:
                user = (await access.users_by_id(session, [user_id])).get(user_id)
            if user is not None:
                return user
        raise ToolError("No user is signed in for this conversation.")

    @server.tool(annotations=_READ_ONLY)
    async def list_my_trips() -> TripList:
        """List the trips the user participates in, with dates, travelers, budget and role."""
        user = await acting_user()
        with _reported():
            found = await trips.list_trips(readers().sessions, user)
        return TripList(trips=[_summary(trip) for trip in found])

    @server.tool(annotations=_READ_ONLY)
    async def get_trip(trip_id: TripId) -> TripDetails:
        """Get a trip's details and itinerary: items in order with schedules, estimated
        prices, quote validity and restrictions, plus warnings about conflicts, dates
        outside the trip, expired quotes and the budget."""
        user = await acting_user()
        sessions = readers().sessions
        with _reported():
            trip = await trips.get_trip(sessions, user, trip_id)
            itinerary = await trips.get_itinerary(sessions, user, trip_id)
        return TripDetails(
            trip=_summary(trip),
            as_of=itinerary.as_of,
            items=[
                ItemOut(
                    id=item.id,
                    category=item.category,
                    title=item.title,
                    description=item.description,
                    origin=item.origin,
                    destination=item.destination,
                    starts_at=item.starts_at,
                    ends_at=item.ends_at,
                    travelers=item.travelers,
                    estimated_price_usd=format_amount(item.price),
                    quote_valid_until=item.valid_until,
                    available_when_quoted=item.available,
                    restrictions=list(item.restrictions),
                    booking_in_progress_or_confirmed=item.held,
                )
                for item in (view.item for view in itinerary.items)
            ],
            warnings=[
                WarningOut(code=warning.code, message=warning.message, item_ids=[*warning.item_ids])
                for warning in itinerary.warnings
            ],
            estimated_total_usd=format_amount(itinerary.estimated_total),
            remaining_budget_usd=format_amount(itinerary.budget - itinerary.estimated_total),
        )

    @server.tool(annotations=_READ_ONLY)
    async def get_budget(trip_id: TripId) -> BudgetOut:
        """Get the trip's costs: each item as confirmed, in progress or estimate, the totals,
        what remains of the budget and the share per traveler."""
        user = await acting_user()
        with _reported():
            budget = await bookings.get_budget(readers().sessions, user, trip_id)
        return BudgetOut(
            as_of=budget.as_of,
            budget_usd=format_amount(budget.budget),
            lines=[
                BudgetLineOut(
                    item_id=line.item.id,
                    title=line.item.title,
                    status=line.status,
                    amount_usd=format_amount(line.amount),
                    quote_expired=line.quote_expired,
                    needs_review=line.needs_review,
                )
                for line in budget.lines
            ],
            confirmed_usd=format_amount(budget.total("confirmed")),
            in_progress_usd=format_amount(budget.total("in_progress")),
            estimated_usd=format_amount(budget.total("estimate")),
            total_usd=format_amount(budget.total()),
            remaining_usd=format_amount(budget.remaining),
            used_percent=str(budget.used_percent),
            per_traveler_usd=[format_amount(share) for share in budget.per_traveler],
            rules=list(bookings.RULES),
        )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def search_offers(
        trip_id: TripId,
        category: Annotated[Category, Field(description="What to search for.")],
        destination: Annotated[
            str | None, Field(description="Default: the trip's first destination.")
        ] = None,
        origin: Annotated[
            str | None, Field(description="Where the journey starts; required for transport.")
        ] = None,
        starts_on: Annotated[date | None, Field(description="Default: the trip's start.")] = None,
        ends_on: Annotated[date | None, Field(description="Default: the trip's end.")] = None,
        travelers: Annotated[
            int | None, Field(ge=1, le=20, description="Default: the trip's travelers.")
        ] = None,
    ) -> SearchOut:
        """Search the travel provider for transport, accommodation or activities for a trip.
        Results are ranked against the itinerary and the remaining budget, each with the
        reasons for its place. They are quotes, not reservations."""
        user = await acting_user()
        with _reported():
            found, _ = await readers().searches.search(
                user,
                trip_id,
                category=category,
                destination=destination,
                origin=origin,
                starts_on=starts_on,
                ends_on=ends_on,
                travelers=travelers,
            )
        return SearchOut(
            search_id=found.id,
            outcome=found.outcome,
            category=found.query.category,
            destination=found.query.destination,
            origin=found.query.origin,
            starts_on=found.query.starts_on,
            ends_on=found.query.ends_on,
            travelers=found.query.travelers,
            searched_at=found.searched_at,
            candidates=[
                CandidateOut(
                    offer=OfferOut.of(candidate.offer),
                    quote_expired=candidate.expired,
                    already_in_itinerary=candidate.in_itinerary,
                    fits_remaining_budget=candidate.fits_budget,
                    conflicts_with_item_ids=[*candidate.conflicts_with],
                    reasons=[*candidate.reasons],
                )
                for candidate in found.candidates
            ],
            unavailable_offers_left_out=found.unavailable,
            supplier_warnings=[
                SupplierWarningOut(
                    supplier=warning.provider_id, code=warning.code, message=warning.message
                )
                for warning in found.warnings
            ],
            remaining_budget_usd=format_amount(found.remaining_budget),
        )

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def get_offer(
        trip_id: TripId,
        offer_id: Annotated[str, Field(min_length=1, max_length=128)],
    ) -> OfferOut:
        """Get an offer's current terms from the travel provider: price, availability,
        schedule, restrictions and how long the quote is valid."""
        user = await acting_user()
        with _reported():
            async with readers().sessions() as session:
                await access.authorize(session, user, trip_id, Action.SEARCH)
            offer = await readers().provider.get_offer(offer_id)
        return OfferOut.of(offer)

    @server.tool(annotations=_READ_ONLY)
    async def get_booking_statuses(trip_id: TripId) -> BookingStatuses:
        """Get every booking attempt of the trip and where it stands, oldest first."""
        user = await acting_user()
        with _reported():
            async with readers().sessions() as session:
                await access.authorize(session, user, trip_id, Action.READ_TRIP)
                attempts = await bookings.attempts_in(session, trip_id)
        return BookingStatuses(
            attempts=[
                AttemptOut(
                    item_id=attempt.item_id,
                    title=attempt.title,
                    attempt=attempt.attempt,
                    status=attempt.status,
                    accepted_price_usd=format_amount(attempt.accepted_price),
                    needs_review=attempt.needs_review,
                    failure_message=attempt.failure_message,
                    requested_at=attempt.created_at,
                )
                for attempt in attempts
            ]
        )

    return server


def mcp_app(server: MCPServer) -> Starlette:
    """The server over streamable HTTP, to mount at ``/mcp``. Run its session manager
    for the application's lifetime.

    Stateless with JSON responses: no MCP session lives between requests, so any API
    process can answer any call. DNS rebinding protection guards servers that trust
    whoever can reach them; this one demands a bearer token on every request.
    """
    return server.streamable_http_app(
        streamable_http_path="/",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
