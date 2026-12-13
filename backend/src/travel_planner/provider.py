"""Client of the external travel provider, through its public HTTP contract only (ADR-0011).

Every call has a timeout, so no request of ours waits on the provider indefinitely. A
response that is missing, late, rate-limited or malformed becomes ``ProviderUnavailableError``:
the caller learns that the provider gave no usable answer, never a guessed one.
"""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal
from typing import Any, Literal
from urllib.parse import quote

import httpx2
import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from travel_planner.money import Money, usd
from travel_planner.problems import Problem

logger = structlog.get_logger("travel_planner.provider")

Category = Literal["transport", "accommodation", "activity"]

# When the provider sends no Retry-After of its own.
DEFAULT_RETRY_AFTER_SECONDS = 5


class _Contract(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="ignore", frozen=True
    )


class Offer(_Contract):
    """Current terms of an offer, as the provider's ``Offer`` schema describes them.

    The price is the total for all travelers and the whole segment, stay or activity. It
    is a quote: no inventory is held and it can change until a booking is accepted.
    """

    id: str = Field(min_length=1, max_length=128)
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None = None
    # The provider's own UTC offsets are kept: they are the local time at the place.
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    travelers: int
    price: Money
    revision: str
    available: bool
    valid_until: AwareDatetime
    restrictions: tuple[str, ...] = ()

    @property
    def amount(self) -> Decimal:
        return self.price.amount


class SupplierWarning(_Contract):
    """A supplier that failed during a search that others answered."""

    provider_id: str
    code: str
    message: str


class SearchResult(_Contract):
    """A complete or partial answer. Search holds no inventory and guarantees no price."""

    offers: tuple[Offer, ...]
    # True exactly when at least one supplier failed and at least one answered.
    partial: bool
    warnings: tuple[SupplierWarning, ...]
    searched_at: AwareDatetime


class BookingFailure(_Contract):
    code: str
    message: str


class Booking(_Contract):
    """A booking the provider accepted. ``offer`` is the immutable snapshot it accepted.

    ``pending`` may still become ``confirmed`` or ``failed``; those two never change.
    """

    id: str
    client_reference: str
    offer: Offer
    status: Literal["pending", "confirmed", "failed"]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    failure: BookingFailure | None = None


class ProviderError(Exception):
    """The provider did not give the answer the caller needed."""


class OfferNotFoundError(ProviderError):
    """The provider has no offer with that id."""


class RequestRejectedError(ProviderError):
    """The provider understood the request and refused it (400); ``message`` says why."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class BookingRefusedError(ProviderError):
    """The provider answered a booking request with 409: no booking was created by it.

    ``code`` is the contract's: ``OFFER_CHANGED``, ``OFFER_UNAVAILABLE``,
    ``IDEMPOTENCY_CONFLICT`` or ``REFERENCE_CONFLICT``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ProviderUnavailableError(ProviderError):
    """No usable answer: unreachable, timed out, rate-limited, failing or malformed.

    ``retry_after`` is the provider's own hint in seconds, when it sent one. For a
    request that changes something, this is not proof that nothing happened.
    """

    def __init__(self, reason: str, *, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after

    def problem(self, consequence: str) -> Problem:
        """A 503 that says what did not happen as a result, and when to try again."""
        retry_after = self.retry_after or DEFAULT_RETRY_AFTER_SECONDS
        return Problem(
            503,
            f"The travel provider did not answer ({self.reason}), so {consequence}. "
            f"Try again in {retry_after} seconds.",
            code="provider_unavailable",
            extra={"reason": self.reason, "retry_after_seconds": retry_after},
            headers={"Retry-After": str(retry_after)},
        )


def _retry_after(response: httpx2.Response) -> int | None:
    value = response.headers.get("Retry-After", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


def _error(response: httpx2.Response) -> tuple[str, str]:
    """The contract's ``Error``: its code and message."""
    try:
        body = response.json()
        return str(body["code"]), str(body["message"])
    except (ValueError, KeyError, TypeError):
        return "", "The provider rejected the request."


class ProviderClient:
    def __init__(self, base_url: str, token: str, *, timeout_seconds: float) -> None:
        self._http = httpx2.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout_seconds,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get_offer(self, offer_id: str) -> Offer:
        """The latest quote and availability of an offer (``GET /offers/{offerId}``)."""
        offer = await self._call(
            "getOffer", Offer, "GET", f"offers/{quote(offer_id, safe='')}", missing_is_none=True
        )
        if offer is None:
            raise OfferNotFoundError(offer_id)
        return offer

    async def search(
        self,
        *,
        category: Category,
        destination: str,
        origin: str | None,
        starts_on: date,
        ends_on: date,
        travelers: int,
    ) -> SearchResult:
        """Offers from every supplier of the category (``POST /offers/search``).

        A partial answer is an answer: it names the suppliers that failed. Only when no
        supplier answers does this raise ``ProviderUnavailableError``.
        """
        body: dict[str, Any] = {
            "category": category,
            "destination": destination,
            "startsOn": starts_on.isoformat(),
            "endsOn": ends_on.isoformat(),
            "travelers": travelers,
        }
        if origin is not None:
            body["origin"] = origin
        result = await self._call("searchOffers", SearchResult, "POST", "offers/search", json=body)
        assert result is not None  # noqa: S101  (only missing_is_none returns None)
        return result

    async def create_booking(
        self,
        *,
        idempotency_key: str,
        client_reference: str,
        offer_id: str,
        expected_revision: str,
        expected_price: Decimal,
    ) -> Booking:
        """Request a booking, or replay the one this key already created (``POST /bookings``).

        Safe to repeat with the same key and body: the provider returns the same booking.
        ``BookingRefusedError`` means this request created nothing.
        ``ProviderUnavailableError`` means the outcome is not known.
        """
        booking = await self._call(
            "createBooking",
            Booking,
            "POST",
            "bookings",
            json={
                "clientReference": client_reference,
                "offerId": offer_id,
                "expectedOfferRevision": expected_revision,
                "expectedPrice": usd(expected_price).model_dump(mode="json"),
            },
            headers={"Idempotency-Key": idempotency_key},
        )
        assert booking is not None  # noqa: S101
        return booking

    async def get_booking(self, booking_id: str) -> Booking | None:
        """Current state of a booking (``GET /bookings/{bookingId}``); None if not visible."""
        return await self._call(
            "getBooking",
            Booking,
            "GET",
            f"bookings/{quote(booking_id, safe='')}",
            missing_is_none=True,
        )

    async def get_booking_by_reference(self, client_reference: str) -> Booking | None:
        """The booking accepted for a reference (``GET /bookings/by-reference/{ref}``).

        None means no accepted booking is visible now. That is not proof of rejection: a
        request still in flight may complete later.
        """
        return await self._call(
            "getBookingByReference",
            Booking,
            "GET",
            f"bookings/by-reference/{quote(client_reference, safe='')}",
            missing_is_none=True,
        )

    async def _call[T: BaseModel](
        self,
        operation: str,
        model: type[T],
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        missing_is_none: bool = False,
    ) -> T | None:
        started = time.perf_counter()

        def unavailable(
            reason: str, response: httpx2.Response | None = None
        ) -> ProviderUnavailableError:
            # 401 means our own configuration is wrong (PROVIDER_TOKEN): one for operators.
            log = logger.error if reason == "unauthorized" else logger.warning
            log(
                "provider call failed",
                operation=operation,
                reason=reason,
                status=response.status_code if response is not None else None,
                provider_request_id=(
                    response.headers.get("X-Request-Id") if response is not None else None
                ),
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            retry_after = _retry_after(response) if response is not None else None
            return ProviderUnavailableError(reason, retry_after=retry_after)

        try:
            response = await self._http.request(method, path, json=json, headers=headers)
        except httpx2.TimeoutException as error:
            raise unavailable("timeout") from error
        except httpx2.TransportError as error:
            raise unavailable("unreachable") from error
        if response.status_code == 404 and missing_is_none:
            return None
        if response.status_code == 400:
            raise RequestRejectedError(_error(response)[1])
        if response.status_code == 409:
            raise BookingRefusedError(*_error(response))
        if response.status_code not in {200, 201}:
            reason = {429: "rate_limited", 401: "unauthorized"}.get(response.status_code, "error")
            raise unavailable(reason, response)
        try:
            return model.model_validate_json(response.content)
        except ValidationError as error:
            raise unavailable("invalid_response", response) from error
