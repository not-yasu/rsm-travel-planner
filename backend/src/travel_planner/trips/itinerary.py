"""What an itinerary is missing or gets wrong, derived from its items (US-04, US-05).

Pure functions over values: nothing here is stored, so a warning can never be stale
(ADR-0009). The rules are deliberately simple, and ``RULES`` states them for the people
reading the warnings.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, localcontext
from itertools import combinations
from typing import Any, Literal

Category = Literal["transport", "accommodation", "activity"]

RULES = (
    "A price is an estimate until it is booked; after its valid_until it must be refreshed.",
    "Transport and activities conflict when their times overlap; so do two accommodations. "
    "An accommodation does not conflict with what happens during the stay.",
    "Travel time between places is not considered.",
    "Days are the local dates the provider gives for each option.",
    "Every night from the trip's start date to its end date is expected to have an "
    "accommodation, and the trip at least one transport.",
)


@dataclass(frozen=True, slots=True)
class Item:
    id: uuid.UUID
    offer_id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None
    # In the provider's local offset for the place.
    starts_at: datetime
    ends_at: datetime
    travelers: int
    price: Decimal
    revision: str
    available: bool
    valid_until: datetime
    restrictions: tuple[str, ...]
    quoted_at: datetime
    position: Decimal
    version: int
    updated_at: datetime
    updated_by: uuid.UUID
    # A booking of it is in progress or confirmed; it cannot be removed or re-quoted.
    held: bool = False


@dataclass(frozen=True, slots=True)
class Warning:
    code: str
    message: str
    item_ids: tuple[uuid.UUID, ...] = ()
    details: dict[str, Any] | None = None


def conflicts_with(
    category: Category, starts_at: datetime, ends_at: datetime, items: list[Item]
) -> list[Item]:
    """The items that something of this category and schedule would conflict with.

    Two stays conflict, and so do two things one has to be present at; never a stay
    against an event. Intervals are half-open: one ending exactly when the next starts
    is not a conflict.
    """
    stay = category == "accommodation"
    return [
        item
        for item in items
        if (item.category == "accommodation") == stay
        and starts_at < item.ends_at
        and item.starts_at < ends_at
    ]


def _conflicting(first: Item, second: Item) -> bool:
    return bool(conflicts_with(first.category, first.starts_at, first.ends_at, [second]))


def _nights(items: list[Item]) -> set[date]:
    nights: set[date] = set()
    for item in items:
        if item.category == "accommodation":
            night = item.starts_at.date()
            while night < item.ends_at.date():
                nights.add(night)
                night += timedelta(days=1)
    return nights


def _ranges(days: list[date]) -> list[tuple[date, date]]:
    """Consecutive days as (first, last) ranges."""
    ranges: list[tuple[date, date]] = []
    for day in days:
        if ranges and day - ranges[-1][1] == timedelta(days=1):
            ranges[-1] = (ranges[-1][0], day)
        else:
            ranges.append((day, day))
    return ranges


def estimated_total(items: list[Item]) -> Decimal:
    # Exact: provider amounts are whole cents and sums are never rounded (ADR-0012).
    return sum((item.price for item in items), Decimal("0.00"))


def warnings(
    items: list[Item], *, start_date: date, end_date: date, budget: Decimal, now: datetime
) -> list[Warning]:
    found: list[Warning] = []
    for item in items:
        if not item.available:
            found.append(
                Warning(
                    "offer_unavailable",
                    f"{item.title} is no longer available; remove it or choose another option.",
                    (item.id,),
                )
            )
        elif item.valid_until <= now:
            found.append(
                Warning(
                    "price_expired",
                    f"The price of {item.title} expired at {item.valid_until.isoformat()}; "
                    "refresh it to see the current terms.",
                    (item.id,),
                    {"valid_until": item.valid_until.isoformat()},
                )
            )
        if item.starts_at.date() < start_date or item.ends_at.date() > end_date:
            found.append(
                Warning(
                    "outside_trip_dates",
                    f"{item.title} ({item.starts_at.date()} to {item.ends_at.date()}) is "
                    f"outside the trip dates ({start_date} to {end_date}).",
                    (item.id,),
                )
            )
    for first, second in combinations(sorted(items, key=lambda item: item.starts_at), 2):
        if _conflicting(first, second):
            found.append(
                Warning(
                    "schedule_overlap",
                    f"{first.title} and {second.title} overlap.",
                    (first.id, second.id),
                )
            )
    covered = _nights(items)
    trip_nights = [
        start_date + timedelta(days=offset) for offset in range((end_date - start_date).days)
    ]
    for first_night, last_night in _ranges(
        [night for night in trip_nights if night not in covered]
    ):
        nights = (last_night - first_night).days + 1
        message = (
            f"No accommodation for the night of {first_night}."
            if nights == 1
            else f"No accommodation for the {nights} nights from {first_night} to {last_night}."
        )
        details = {"from": first_night.isoformat(), "to": last_night.isoformat()}
        found.append(Warning("night_without_accommodation", message, details=details))
    if not any(item.category == "transport" for item in items):
        found.append(Warning("no_transport", "The itinerary has no transport yet."))
    total = estimated_total(items)
    if total > budget:
        found.append(
            Warning(
                "over_budget",
                f"The estimated total ({total} USD) is {total - budget} USD over the "
                f"budget ({budget} USD).",
            )
        )
    return found


def position_between(before: Decimal | None, after: Decimal | None) -> Decimal:
    """A position strictly between two neighbours; ``None`` is the open end of the list.

    Halving a decimal is exact given enough digits, so the midpoint never collides
    with a neighbour; each split of the same gap costs one more digit.
    """
    if before is not None and after is not None:
        with localcontext() as exact:
            exact.prec = 1000
            return (before + after) * Decimal("0.5")
    if before is not None:
        return before + 1
    if after is not None:
        return after - 1
    return Decimal(1)
