"""HTTP surface of search: four distinguishable outcomes, and how old each answer is."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from travel_planner.access import CurrentUser
from travel_planner.money import Money, usd
from travel_planner.problems import Problem
from travel_planner.provider import Category, ProviderUnavailableError, RequestRejectedError
from travel_planner.search.ranking import Candidate
from travel_planner.search.service import Outcome, Search, Searches

Place = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SearchIn(BaseModel):
    """Only the category is required; the rest defaults to the trip's own values."""

    model_config = ConfigDict(extra="forbid")

    category: Category
    destination: Place | None = Field(
        default=None, description="Defaults to the trip's first destination."
    )
    origin: Place | None = Field(default=None, description="Required for transport.")
    starts_on: date | None = Field(default=None, description="Defaults to the trip's start date.")
    ends_on: date | None = Field(default=None, description="Defaults to the trip's end date.")
    travelers: int | None = Field(
        default=None, ge=1, le=20, description="Defaults to the trip's party size."
    )


class QueryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    category: Category
    destination: str
    origin: str | None
    starts_on: date
    ends_on: date
    travelers: int


class ResultOut(BaseModel):
    offer_id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    travelers: int
    # The total for all travelers and the whole stay, segment or activity.
    price: Money
    # A search offer is a quote: nothing is held and the price is not guaranteed.
    price_status: Literal["estimate"] = "estimate"
    revision: str
    available: bool
    valid_until: AwareDatetime
    # valid_until has passed; the terms are read again when the option is added.
    expired: bool
    restrictions: list[str]
    in_itinerary: bool
    fits_budget: bool
    # Itinerary items whose schedule it overlaps.
    conflicts_with: list[uuid.UUID]
    # Why it is listed where it is.
    reasons: list[str]

    @classmethod
    def of(cls, candidate: Candidate) -> ResultOut:
        offer = candidate.offer
        return cls(
            offer_id=offer.id,
            provider_id=offer.provider_id,
            category=offer.category,
            title=offer.title,
            description=offer.description,
            destination=offer.destination,
            origin=offer.origin,
            starts_at=offer.starts_at,
            ends_at=offer.ends_at,
            travelers=offer.travelers,
            price=offer.price,
            revision=offer.revision,
            available=offer.available,
            valid_until=offer.valid_until,
            expired=candidate.expired,
            restrictions=list(offer.restrictions),
            in_itinerary=candidate.in_itinerary,
            fits_budget=candidate.fits_budget,
            conflicts_with=list(candidate.conflicts_with),
            reasons=list(candidate.reasons),
        )


class SupplierFailureOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    provider_id: str
    code: str
    message: str


def _message(search: Search) -> str:
    left_out = f" {search.unavailable} more are no longer available." if search.unavailable else ""
    if search.outcome == "partial":
        failed = ", ".join(warning.provider_id for warning in search.warnings)
        return (
            f"Some suppliers did not answer ({failed}), so options may be missing. "
            f"The {len(search.candidates)} from the suppliers that answered are listed.{left_out}"
        )
    if search.outcome == "empty":
        return f"Every supplier answered and none has an option for this search.{left_out}"
    return f"Every supplier answered: {len(search.candidates)} options.{left_out}"


class SearchOut(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    query: QueryOut
    # A failed search has no body like this one: it is a 503 with Retry-After.
    outcome: Outcome
    message: str
    # True when this answer was already stored, or was being fetched for someone else.
    reused: bool
    suppliers_failed: list[SupplierFailureOut]
    # Freshness: when the provider searched, when its answer arrived, and how old it was
    # at as_of. The same query for this trip gets this answer until fresh_until.
    searched_at: AwareDatetime
    fetched_at: AwareDatetime
    fresh_until: AwareDatetime
    as_of: AwareDatetime
    age_seconds: int
    # Best fit first; see each result's reasons.
    results: list[ResultOut]
    unavailable_count: int
    # What is left of the budget after the itinerary's estimates; null when over budget.
    remaining_budget: Money | None

    @classmethod
    def of(cls, search: Search, *, reused: bool) -> SearchOut:
        return cls(
            id=search.id,
            trip_id=search.trip_id,
            query=QueryOut.model_validate(search.query),
            outcome=search.outcome,
            message=_message(search),
            reused=reused,
            suppliers_failed=[
                SupplierFailureOut.model_validate(warning) for warning in search.warnings
            ],
            searched_at=search.searched_at,
            fetched_at=search.fetched_at,
            fresh_until=search.fresh_until,
            as_of=search.as_of,
            age_seconds=max(0, int((search.as_of - search.fetched_at).total_seconds())),
            results=[ResultOut.of(candidate) for candidate in search.candidates],
            unavailable_count=search.unavailable,
            remaining_budget=(
                usd(search.remaining_budget) if search.remaining_budget >= Decimal(0) else None
            ),
        )


type _Responses = dict[int | str, dict[str, Any]]
_errors: _Responses = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip or search, or you are not a participant."},
}

router = APIRouter(tags=["search"])


@router.post(
    "/trips/{trip_id}/searches",
    status_code=201,
    responses={
        **_errors,
        200: {"description": "The stored answer to the same query, still fresh, is reused."},
        422: {"description": "The query is invalid, or the provider rejected it."},
        503: {"description": "Failed search: no supplier answered. See Retry-After."},
    },
)
async def search(
    trip_id: uuid.UUID, body: SearchIn, user: CurrentUser, request: Request, response: Response
) -> SearchOut:
    """Search the provider's options of one category for the trip.

    The answer is stored and has an id. The same query for the same trip within the
    freshness window returns that stored answer (200) instead of asking the provider again.
    """
    searches: Searches = request.app.state.searches
    try:
        found, reused = await searches.search(
            user,
            trip_id,
            category=body.category,
            destination=body.destination,
            origin=body.origin,
            starts_on=body.starts_on,
            ends_on=body.ends_on,
            travelers=body.travelers,
        )
    except ProviderUnavailableError as error:
        raise error.problem("no options could be searched") from None
    except RequestRejectedError as error:
        raise Problem(
            422, f"The provider rejected the search: {error.message}", code="search_rejected"
        ) from None
    response.status_code = 200 if reused else 201
    response.headers["Location"] = f"/api/searches/{found.id}"
    return SearchOut.of(found, reused=reused)


@router.get("/searches/{search_id}", responses=_errors)
async def get_search(search_id: uuid.UUID, user: CurrentUser, request: Request) -> SearchOut:
    """A stored search as it was answered, ranked against the trip as it is now."""
    searches: Searches = request.app.state.searches
    return SearchOut.of(await searches.get(user, search_id), reused=True)
