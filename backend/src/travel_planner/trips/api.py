"""HTTP surface of trips: validation with actionable errors, ETag and If-Match."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Self

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from travel_planner.access import CurrentUser, Role
from travel_planner.money import Money, usd
from travel_planner.problems import Problem
from travel_planner.trips import service
from travel_planner.trips.service import StaleVersionError, Trip

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Destinations = Annotated[list[Name], Field(min_length=1, max_length=20)]
# The provider's own limits for a party (docs/assignment/openAPI.json).
Travelers = Annotated[int, Field(ge=1, le=20)]


def _positive(budget: Money) -> Money:
    if budget.amount <= Decimal(0):
        raise ValueError("the budget must be greater than 0.00")
    return budget


class TripIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    destinations: Destinations
    start_date: date
    end_date: date
    travelers: Travelers
    budget: Money

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _positive(self.budget)
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        return self


class TripPatch(BaseModel):
    """Only the fields sent are changed."""

    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    destinations: Destinations | None = None
    start_date: date | None = None
    end_date: date | None = None
    travelers: Travelers | None = None
    budget: Money | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("send at least one field to change")
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        if self.budget is not None:
            _positive(self.budget)
        return self

    def changes(self) -> dict[str, Any]:
        values: dict[str, Any] = {field: getattr(self, field) for field in self.model_fields_set}
        if self.budget is not None:
            values["budget"] = self.budget.amount
        return values


class UserRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    display_name: str


class TripOut(BaseModel):
    id: uuid.UUID
    name: str
    destinations: list[str]
    start_date: date
    end_date: date
    travelers: int
    budget: Money
    # Send it back as If-Match ("<version>") when changing the trip.
    version: int
    # The requesting user's role on this trip.
    role: Role
    created_at: datetime
    updated_at: datetime
    updated_by: UserRef

    @classmethod
    def of(cls, trip: Trip) -> TripOut:
        return cls(
            id=trip.id,
            name=trip.name,
            destinations=trip.destinations,
            start_date=trip.start_date,
            end_date=trip.end_date,
            travelers=trip.travelers,
            budget=usd(trip.budget),
            version=trip.version,
            role=trip.role,
            created_at=trip.created_at,
            updated_at=trip.updated_at,
            updated_by=UserRef.model_validate(trip.updated_by),
        )


def _etag(trip: Trip) -> str:
    return f'"{trip.version}"'


_ETAG = re.compile(r'"(\d{1,9})"')


def expected_version(if_match: str | None) -> int | None:
    if if_match is None:
        return None
    match = _ETAG.fullmatch(if_match.strip())
    if match is None:
        raise Problem(
            400,
            'If-Match must be the ETag you read, such as "3".',
            code="invalid_if_match",
        )
    return int(match.group(1))


type _Responses = dict[int | str, dict[str, Any]]
_trip_errors: _Responses = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip, or you are not a participant."},
}

router = APIRouter(tags=["trips"])


@router.post("/trips", status_code=201, responses={401: _trip_errors[401]})
async def create_trip(
    body: TripIn, user: CurrentUser, request: Request, response: Response
) -> TripOut:
    """Create a trip. Its creator is its organizer."""
    trip = await service.create_trip(
        request.app.state.sessions,
        user,
        name=body.name,
        destinations=body.destinations,
        start_date=body.start_date,
        end_date=body.end_date,
        travelers=body.travelers,
        budget=body.budget.amount,
    )
    response.headers["Location"] = f"/api/trips/{trip.id}"
    response.headers["ETag"] = _etag(trip)
    return TripOut.of(trip)


@router.get("/trips", responses={401: _trip_errors[401]})
async def list_trips(user: CurrentUser, request: Request) -> list[TripOut]:
    """The trips you participate in, earliest first."""
    trips = await service.list_trips(request.app.state.sessions, user)
    return [TripOut.of(trip) for trip in trips]


@router.get("/trips/{trip_id}", responses=_trip_errors)
async def get_trip(
    trip_id: uuid.UUID, user: CurrentUser, request: Request, response: Response
) -> TripOut:
    trip = await service.get_trip(request.app.state.sessions, user, trip_id)
    response.headers["ETag"] = _etag(trip)
    return TripOut.of(trip)


@router.patch(
    "/trips/{trip_id}",
    responses={
        **_trip_errors,
        403: {"description": "Only the organizer changes destinations, dates and budget."},
        412: {"description": "The trip changed since you read it; `current` is its state now."},
        428: {"description": "If-Match is required."},
    },
)
async def update_trip(
    trip_id: uuid.UUID,
    body: TripPatch,
    user: CurrentUser,
    request: Request,
    response: Response,
    if_match: Annotated[str | None, Header()] = None,
) -> TripOut:
    """Change the trip, if it is still the version you read (If-Match)."""
    try:
        trip = await service.update_trip(
            request.app.state.sessions,
            user,
            trip_id,
            expected_version=expected_version(if_match),
            changes=body.changes(),
        )
    except StaleVersionError as stale:
        current = stale.current
        raise Problem(
            412,
            f"{current.updated_by.display_name} changed this trip after you loaded it. "
            "Nothing of yours was saved; review the current version and apply your change again.",
            code="version_conflict",
            extra={"current": TripOut.of(current).model_dump(mode="json")},
            headers={"ETag": _etag(current)},
        ) from None
    response.headers["ETag"] = _etag(trip)
    return TripOut.of(trip)
