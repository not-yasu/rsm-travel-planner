"""Client of the external travel provider, through its public HTTP contract only (ADR-0011).

Every call has a timeout, so no request of ours waits on the provider indefinitely. A
response that is missing, late, rate-limited or malformed becomes ``ProviderUnavailableError``:
the caller learns that the provider gave no usable answer, never a guessed one.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import quote

import httpx2
import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from travel_planner.money import Money

logger = structlog.get_logger("travel_planner.provider")

Category = Literal["transport", "accommodation", "activity"]


class Offer(BaseModel):
    """Current terms of an offer, as the provider's ``Offer`` schema describes them.

    The price is the total for all travelers and the whole segment, stay or activity. It
    is a quote: no inventory is held and it can change until a booking is accepted.
    """

    model_config = ConfigDict(alias_generator=to_camel, extra="ignore", frozen=True)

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


class ProviderError(Exception):
    """The provider did not give the answer the caller needed."""


class OfferNotFoundError(ProviderError):
    """The provider has no offer with that id."""


class ProviderUnavailableError(ProviderError):
    """No usable answer: unreachable, timed out, rate-limited, failing or malformed.

    ``retry_after`` is the provider's own hint in seconds, when it sent one.
    """

    def __init__(self, reason: str, *, retry_after: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


def _retry_after(response: httpx2.Response) -> int | None:
    value = response.headers.get("Retry-After", "")
    return int(value) if value.isdigit() and int(value) > 0 else None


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
        started = datetime.now().astimezone()
        try:
            response = await self._http.get(f"offers/{quote(offer_id, safe='')}")
        except httpx2.TimeoutException as error:
            raise self._unavailable("getOffer", "timeout", started) from error
        except httpx2.TransportError as error:
            raise self._unavailable("getOffer", "unreachable", started) from error
        if response.status_code == 404:
            raise OfferNotFoundError(offer_id)
        if response.status_code != 200:
            reason = {429: "rate_limited", 401: "unauthorized"}.get(response.status_code, "error")
            raise self._unavailable(
                "getOffer", reason, started, response=response, retry_after=_retry_after(response)
            )
        try:
            return Offer.model_validate_json(response.content)
        except ValidationError as error:
            raise self._unavailable("getOffer", "invalid_response", started, response) from error

    def _unavailable(
        self,
        operation: str,
        reason: str,
        started: datetime,
        response: httpx2.Response | None = None,
        retry_after: int | None = None,
    ) -> ProviderUnavailableError:
        # 401 means our own configuration is wrong (PROVIDER_TOKEN): an error for operators.
        log = logger.error if reason == "unauthorized" else logger.warning
        log(
            "provider call failed",
            operation=operation,
            reason=reason,
            status=response.status_code if response is not None else None,
            provider_request_id=response.headers.get("X-Request-Id") if response else None,
            duration_ms=round((datetime.now().astimezone() - started).total_seconds() * 1000, 1),
        )
        return ProviderUnavailableError(reason, retry_after=retry_after)
