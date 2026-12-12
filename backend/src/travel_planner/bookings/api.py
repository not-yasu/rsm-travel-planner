"""HTTP surface of bookings: an explicit request, and an outcome that is never guessed."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from travel_planner.access import CurrentUser
from travel_planner.bookings.service import Bookings, BookingView, Status, TermsChangedError
from travel_planner.money import Money, usd
from travel_planner.problems import Problem
from travel_planner.provider import Category, Offer, ProviderUnavailableError
from travel_planner.trips import UserRef


class BookingIn(BaseModel):
    """The terms on the user's screen when they chose to book: sending them is the consent."""

    model_config = ConfigDict(extra="forbid")

    revision: str = Field(min_length=1, max_length=200)
    price: Money


class TermsOut(BaseModel):
    """The option and price a booking is for."""

    offer_id: str
    provider_id: str
    category: Category
    title: str
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    travelers: int
    price: Money
    revision: str
    restrictions: list[str]

    @classmethod
    def of(cls, offer: Offer) -> TermsOut:
        return cls(
            offer_id=offer.id,
            provider_id=offer.provider_id,
            category=offer.category,
            title=offer.title,
            starts_at=offer.starts_at,
            ends_at=offer.ends_at,
            travelers=offer.travelers,
            price=offer.price,
            revision=offer.revision,
            restrictions=list(offer.restrictions),
        )


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    at: AwareDatetime
    from_status: str | None
    to_status: str
    cause: str


# What each status means for the person, and what they can do next (US-08).
_EXPLAINED: dict[str, tuple[str, list[str]]] = {
    "requested": (
        "The booking was requested and is waiting to be sent to the provider.",
        ["Wait: this page shows the outcome when the provider answers."],
    ),
    "submitting": (
        "The booking is being sent to the provider.",
        ["Wait: this page shows the outcome when the provider answers."],
    ),
    "pending": (
        "The provider accepted the request and has not confirmed it yet. It is not booked yet.",
        ["Wait: the provider's decision is checked automatically.", "Check again now."],
    ),
    "unknown": (
        "The request was sent, and the provider's answer did not arrive. It may or may not be "
        "booked. This is not a failure and not a confirmation.",
        [
            "Wait: the same request is repeated safely until the provider answers; it cannot "
            "create a second booking.",
            "Check again now.",
        ],
    ),
    "confirmed": ("Booked: the provider confirmed it at the accepted price.", []),
    "failed": (
        "The provider accepted the request and then could not complete it. Nothing is booked.",
        ["Request the booking again, or choose another option."],
    ),
    "rejected": (
        "The option was no longer available. Nothing is booked.",
        ["Choose another option."],
    ),
    "needs_confirmation": (
        "The price or terms changed before the provider accepted the booking. Nothing is booked.",
        ["Review the current terms of the item and request the booking again if you accept them."],
    ),
}


class BookingOut(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    item_id: uuid.UUID
    attempt: int
    status: Status
    # Only "confirmed" is a booking. Everything else is a request or its failure.
    booked: bool
    explanation: str
    next_steps: list[str]
    # Automatic checks stopped without an answer; someone has to contact the provider.
    needs_review: bool
    # The terms the user accepted. Once the provider accepts the booking, its own record
    # of them; they do not follow later price changes.
    accepted: TermsOut
    price_status: Literal["confirmed", "not_confirmed"]
    client_reference: str
    provider_booking_id: str | None
    failure: dict[str, str] | None
    requested_by: UserRef
    created_at: AwareDatetime
    updated_at: AwareDatetime
    resolved_at: AwareDatetime | None
    history: list[EventOut]

    @classmethod
    def of(cls, view: BookingView) -> BookingOut:
        explanation, next_steps = _EXPLAINED[view.status]
        if view.needs_review:
            explanation += " Automatic checks have stopped without an answer from the provider."
            next_steps = [
                f"Contact the provider with reference {view.client_reference}.",
                "Check again now.",
            ]
        failure = None
        if view.failure_code is not None:
            failure = {"code": view.failure_code, "message": view.failure_message or ""}
        return cls(
            id=view.id,
            trip_id=view.trip_id,
            item_id=view.item_id,
            attempt=view.attempt,
            status=view.status,
            booked=view.status == "confirmed",
            explanation=explanation,
            next_steps=next_steps,
            needs_review=view.needs_review,
            accepted=TermsOut.of(view.offer).model_copy(
                update={"price": usd(view.accepted_price), "revision": view.accepted_revision}
            ),
            price_status="confirmed" if view.status == "confirmed" else "not_confirmed",
            client_reference=view.client_reference,
            provider_booking_id=view.provider_booking_id,
            failure=failure,
            requested_by=UserRef.model_validate(view.requested_by),
            created_at=view.created_at,
            updated_at=view.updated_at,
            resolved_at=view.resolved_at,
            history=[EventOut.model_validate(event) for event in view.events],
        )


type _Responses = dict[int | str, dict[str, Any]]
_read_errors: _Responses = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip, item or booking, or you are not a participant."},
}
_edit_errors: _Responses = {
    **_read_errors,
    403: {"description": "Viewers cannot request bookings."},
}

router = APIRouter(tags=["bookings"])


@router.post(
    "/trips/{trip_id}/items/{item_id}/bookings",
    status_code=202,
    responses={
        **_edit_errors,
        200: {"description": "The item already has a booking in progress or confirmed."},
        409: {
            "description": "The terms changed (`terms_changed`, with the current ones) or the "
            "option is no longer available (`offer_unavailable`). Nothing was requested."
        },
        503: {"description": "The terms could not be checked; nothing was requested."},
    },
)
async def request_booking(
    trip_id: uuid.UUID,
    item_id: uuid.UUID,
    body: BookingIn,
    user: CurrentUser,
    request: Request,
    response: Response,
) -> BookingOut:
    """Ask to book an item at the price and revision you reviewed.

    The current terms are read from the provider first. If they are not the ones sent,
    nothing is requested and the answer carries the current ones to review. Otherwise
    the request is recorded (202) and sent to the provider in the background; read the
    booking to follow its outcome. Repeating the request returns the same booking.
    """
    bookings: Bookings = request.app.state.bookings
    try:
        view, created = await bookings.request(
            user, trip_id, item_id, revision=body.revision, price=body.price.amount
        )
    except TermsChangedError as changed:
        current = changed.current
        raise Problem(
            409,
            f"The terms of {current.title} are not the ones you reviewed: it is now "
            f"{current.amount:.2f} USD (revision {current.revision}). Nothing was requested; "
            "review the current terms and request the booking again if you accept them.",
            code="terms_changed",
            extra={
                "current": TermsOut.of(current).model_dump(mode="json")
                | {"valid_until": current.valid_until.isoformat()}
            },
        ) from None
    except ProviderUnavailableError as error:
        raise error.problem(
            "the current terms could not be checked and nothing was requested"
        ) from None
    response.status_code = 202 if created else 200
    response.headers["Location"] = f"/api/trips/{trip_id}/bookings/{view.id}"
    return BookingOut.of(view)


@router.get("/trips/{trip_id}/bookings", responses=_read_errors)
async def list_bookings(
    trip_id: uuid.UUID, user: CurrentUser, request: Request
) -> list[BookingOut]:
    """Every booking attempt of the trip with its own outcome, oldest first."""
    bookings: Bookings = request.app.state.bookings
    return [BookingOut.of(view) for view in await bookings.list_for_trip(user, trip_id)]


@router.get("/trips/{trip_id}/bookings/{booking_id}", responses=_read_errors)
async def get_booking(
    trip_id: uuid.UUID, booking_id: uuid.UUID, user: CurrentUser, request: Request
) -> BookingOut:
    bookings: Bookings = request.app.state.bookings
    return BookingOut.of(await bookings.get(user, trip_id, booking_id))


@router.post(
    "/trips/{trip_id}/bookings/{booking_id}/check", status_code=202, responses=_edit_errors
)
async def check_booking(
    trip_id: uuid.UUID, booking_id: uuid.UUID, user: CurrentUser, request: Request
) -> BookingOut:
    """Have an unresolved booking checked with the provider now, instead of at the next retry.

    It never creates a second booking: it looks the booking up, or repeats the same
    idempotent request. For a booking with a final outcome it changes nothing.
    """
    bookings: Bookings = request.app.state.bookings
    return BookingOut.of(await bookings.check(user, trip_id, booking_id))
