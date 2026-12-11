"""Request bodies of the public contract, validated as strictly as the contract's schemas.

Unknown properties, nulls and type coercions (``"2"`` for ``2``) are rejected, matching the
contract's ``additionalProperties: false`` and JSON types; violations become 400 responses.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    StringConstraints,
    model_validator,
)

from provider_mock.catalog import EARLIEST_DATE, LATEST_DATE, Category

MAX_WINDOW_DAYS = 30
MONEY_PATTERN = r"^(0|[1-9][0-9]*)\.[0-9]{2}$"
_CALENDAR_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _calendar_date(value: object) -> object:
    if not isinstance(value, str) or not _CALENDAR_DATE.fullmatch(value):
        raise ValueError("must be a calendar date formatted as YYYY-MM-DD")
    return value


CalendarDate = Annotated[date, BeforeValidator(_calendar_date)]
Text = Annotated[StrictStr, StringConstraints(min_length=1)]
Text128 = Annotated[StrictStr, StringConstraints(min_length=1, max_length=128)]
Text200 = Annotated[StrictStr, StringConstraints(min_length=1, max_length=200)]
Amount = Annotated[StrictStr, StringConstraints(pattern=MONEY_PATTERN)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: Any) -> Any:
        if isinstance(data, dict) and any(value is None for value in data.values()):
            raise ValueError("null is not a valid value for any property")
        return data


class Money(Body):
    amount: Amount
    currency: Literal["USD"]


class SearchRequest(Body):
    category: Category
    destination: Text200
    origin: Text200 | None = None
    starts_on: CalendarDate = Field(alias="startsOn")
    ends_on: CalendarDate = Field(alias="endsOn")
    travelers: Annotated[StrictInt, Field(ge=1, le=20)]
    provider_id: Text128 | None = Field(default=None, alias="providerId")

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.category == "transport" and self.origin is None:
            raise ValueError("origin is required for transport searches")
        if self.ends_on < self.starts_on:
            raise ValueError("endsOn must not be before startsOn")
        if not (self.starts_on >= EARLIEST_DATE and self.ends_on <= LATEST_DATE):
            raise ValueError(f"dates must be between {EARLIEST_DATE} and {LATEST_DATE}")
        if (self.ends_on - self.starts_on).days > MAX_WINDOW_DAYS:
            raise ValueError(f"the date window may span at most {MAX_WINDOW_DAYS} days")
        return self


class CreateBookingRequest(Body):
    client_reference: Text128 = Field(alias="clientReference")
    offer_id: Text128 = Field(alias="offerId")
    expected_offer_revision: Text = Field(alias="expectedOfferRevision")
    expected_price: Money = Field(alias="expectedPrice")

    def fingerprint(self) -> str:
        """Hash of the request's meaning: property order and whitespace do not change it."""
        canonical = json.dumps(
            self.model_dump(mode="json", by_alias=True), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(canonical.encode()).hexdigest()
