"""HTTP surface of the itinerary: items, their order, and the warnings derived from them."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from travel_planner.access import CurrentUser
from travel_planner.money import Money, usd
from travel_planner.problems import Problem
from travel_planner.provider import ProviderUnavailableError
from travel_planner.trips import items
from travel_planner.trips.api import UserRef, expected_version
from travel_planner.trips.items import ItemView, Itinerary, StaleItemError
from travel_planner.trips.itinerary import RULES, Category

# When the provider sends no Retry-After of its own.
DEFAULT_RETRY_AFTER_SECONDS = 5


class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offer_id: str = Field(min_length=1, max_length=128, examples=["tour-lis-alfama_20270411_p2"])


class MoveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Required, so an empty body is not read as "move it first".
    after: uuid.UUID | None = Field(
        description="The item to place this one right after; null to place it first."
    )


class ItemOut(BaseModel):
    id: uuid.UUID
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
    # Nothing here is a confirmed price: it is what the provider quoted at quoted_at.
    price_status: Literal["estimate"] = "estimate"
    revision: str
    available: bool
    valid_until: AwareDatetime
    restrictions: list[str]
    quoted_at: AwareDatetime
    # Send it back as If-Match ("<version>") when moving or removing the item.
    version: int
    updated_at: AwareDatetime
    updated_by: UserRef

    @classmethod
    def of(cls, view: ItemView) -> ItemOut:
        item = view.item
        return cls(
            id=item.id,
            offer_id=item.offer_id,
            provider_id=item.provider_id,
            category=item.category,
            title=item.title,
            description=item.description,
            destination=item.destination,
            origin=item.origin,
            starts_at=item.starts_at,
            ends_at=item.ends_at,
            travelers=item.travelers,
            price=usd(item.price),
            revision=item.revision,
            available=item.available,
            valid_until=item.valid_until,
            restrictions=list(item.restrictions),
            quoted_at=item.quoted_at,
            version=item.version,
            updated_at=item.updated_at,
            updated_by=UserRef.model_validate(view.updated_by),
        )


class WarningOut(BaseModel):
    code: str
    message: str
    item_ids: list[uuid.UUID]
    details: dict[str, Any] | None


class CostsOut(BaseModel):
    """All amounts are estimates until bookings exist (ADR-0012)."""

    estimated_total: Money
    budget: Money
    # Exactly one of the two is set.
    remaining: Money | None
    over_budget_by: Money | None


class ItineraryOut(BaseModel):
    trip_id: uuid.UUID
    as_of: datetime
    items: list[ItemOut]
    warnings: list[WarningOut]
    costs: CostsOut
    # The simplified scheduling rules the warnings follow.
    rules: list[str]

    @classmethod
    def of(cls, itinerary: Itinerary) -> ItineraryOut:
        difference = itinerary.budget - itinerary.estimated_total
        return cls(
            trip_id=itinerary.trip_id,
            as_of=itinerary.as_of,
            items=[ItemOut.of(view) for view in itinerary.items],
            warnings=[
                WarningOut(
                    code=warning.code,
                    message=warning.message,
                    item_ids=list(warning.item_ids),
                    details=warning.details,
                )
                for warning in itinerary.warnings
            ],
            costs=CostsOut(
                estimated_total=usd(itinerary.estimated_total),
                budget=usd(itinerary.budget),
                remaining=usd(difference) if difference >= Decimal(0) else None,
                over_budget_by=usd(-difference) if difference < Decimal(0) else None,
            ),
            rules=list(RULES),
        )


class RefreshOut(BaseModel):
    item: ItemOut
    # Which terms differ from before: price, starts_at, ends_at, travelers, available.
    changed: list[str]


def _etag(view: ItemView) -> str:
    return f'"{view.item.version}"'


def _stale(stale: StaleItemError) -> Problem:
    current = stale.current
    return Problem(
        412,
        f"{current.updated_by.display_name} changed this item after you loaded it. Nothing of "
        "yours was saved; review the current version and apply your change again.",
        code="version_conflict",
        extra={"current": ItemOut.of(current).model_dump(mode="json")},
        headers={"ETag": _etag(current)},
    )


def _provider_unavailable(error: ProviderUnavailableError, consequence: str) -> Problem:
    retry_after = error.retry_after or DEFAULT_RETRY_AFTER_SECONDS
    return Problem(
        503,
        f"The travel provider did not answer ({error.reason}), so {consequence}. "
        f"Try again in {retry_after} seconds.",
        code="provider_unavailable",
        extra={"reason": error.reason, "retry_after_seconds": retry_after},
        headers={"Retry-After": str(retry_after)},
    )


type _Responses = dict[int | str, dict[str, Any]]
_read_errors: _Responses = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip or item, or you are not a participant."},
}
_edit_errors: _Responses = {
    **_read_errors,
    403: {"description": "Viewers cannot edit the itinerary."},
}
_version_errors: _Responses = {
    **_edit_errors,
    412: {"description": "The item changed since you read it; `current` is its state now."},
    428: {"description": "If-Match is required."},
}
_provider_errors: _Responses = {
    503: {"description": "The provider did not answer; nothing was changed. See Retry-After."},
}

router = APIRouter(tags=["itinerary"])


@router.get("/trips/{trip_id}/itinerary", responses=_read_errors)
async def get_itinerary(trip_id: uuid.UUID, user: CurrentUser, request: Request) -> ItineraryOut:
    """The items in order, with warnings and cost totals computed at `as_of`."""
    return ItineraryOut.of(await items.get_itinerary(request.app.state.sessions, user, trip_id))


@router.post(
    "/trips/{trip_id}/items",
    status_code=201,
    responses={
        200: {"description": "The offer was already in the itinerary; this is its item."},
        **_edit_errors,
        409: {"description": "The offer is not available; nothing was added."},
        422: {"description": "Invalid request, or the provider has no such offer."},
        **_provider_errors,
    },
)
async def add_item(
    trip_id: uuid.UUID, body: ItemIn, user: CurrentUser, request: Request, response: Response
) -> ItemOut:
    """Add an offer at the end of the itinerary, with the provider's current terms."""
    state = request.app.state
    try:
        view, created = await items.add_item(
            state.sessions, state.provider, user, trip_id, body.offer_id
        )
    except ProviderUnavailableError as error:
        raise _provider_unavailable(error, "nothing was added") from None
    if not created:
        response.status_code = 200
    response.headers["ETag"] = _etag(view)
    return ItemOut.of(view)


@router.patch("/trips/{trip_id}/items/{item_id}", responses=_version_errors)
async def move_item(
    trip_id: uuid.UUID,
    item_id: uuid.UUID,
    body: MoveIn,
    user: CurrentUser,
    request: Request,
    response: Response,
    if_match: Annotated[str | None, Header()] = None,
) -> ItemOut:
    """Move the item, if it is still the version you read (If-Match)."""
    try:
        view = await items.move_item(
            request.app.state.sessions,
            user,
            trip_id,
            item_id,
            expected_version=expected_version(if_match),
            after=body.after,
        )
    except StaleItemError as stale:
        raise _stale(stale) from None
    response.headers["ETag"] = _etag(view)
    return ItemOut.of(view)


@router.delete("/trips/{trip_id}/items/{item_id}", status_code=204, responses=_version_errors)
async def remove_item(
    trip_id: uuid.UUID,
    item_id: uuid.UUID,
    user: CurrentUser,
    request: Request,
    if_match: Annotated[str | None, Header()] = None,
) -> None:
    """Remove the item, if it is still the version you read (If-Match)."""
    try:
        await items.remove_item(
            request.app.state.sessions,
            user,
            trip_id,
            item_id,
            expected_version=expected_version(if_match),
        )
    except StaleItemError as stale:
        raise _stale(stale) from None


@router.post(
    "/trips/{trip_id}/items/{item_id}/quote", responses={**_edit_errors, **_provider_errors}
)
async def refresh_item(
    trip_id: uuid.UUID, item_id: uuid.UUID, user: CurrentUser, request: Request, response: Response
) -> RefreshOut:
    """Fetch the provider's current terms for the item and say which ones changed."""
    state = request.app.state
    try:
        view, changed = await items.refresh_item(
            state.sessions, state.provider, user, trip_id, item_id
        )
    except ProviderUnavailableError as error:
        raise _provider_unavailable(error, "the item keeps the terms it had") from None
    response.headers["ETag"] = _etag(view)
    return RefreshOut(item=ItemOut.of(view), changed=changed)
