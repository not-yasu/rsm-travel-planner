"""Which offers of a search fit the trip, and why (ADR-0014). Pure, no I/O.

Deliberately simple and visible: every candidate carries the reasons for its place, so a
person or the assistant can check them against the itinerary and the budget.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from travel_planner.provider import Offer
from travel_planner.trips import Item, conflicts_with


@dataclass(frozen=True, slots=True)
class Candidate:
    offer: Offer
    # The quote's validity has passed; its terms are read again when it is added.
    expired: bool
    in_itinerary: bool
    fits_budget: bool
    # Itinerary items its schedule overlaps (Q-007).
    conflicts_with: tuple[uuid.UUID, ...]
    reasons: tuple[str, ...]


def _budget_reason(price: Decimal, remaining: Decimal) -> str:
    if price <= remaining:
        return f"fits the remaining budget: {price:.2f} of {remaining:.2f} USD"
    if remaining <= 0:
        return "the itinerary already uses the whole budget"
    return f"over the remaining budget of {remaining:.2f} USD by {price - remaining:.2f} USD"


def _candidate(offer: Offer, items: list[Item], remaining: Decimal, now: datetime) -> Candidate:
    in_itinerary = any(item.offer_id == offer.id for item in items)
    others = [item for item in items if item.offer_id != offer.id]
    conflicts = conflicts_with(offer.category, offer.starts_at, offer.ends_at, others)
    expired = offer.valid_until <= now
    reasons = [
        "already in the itinerary" if in_itinerary else _budget_reason(offer.amount, remaining),
        f"overlaps with {', '.join(item.title for item in conflicts)}"
        if conflicts
        else "no schedule conflict",
    ]
    if expired:
        reasons.append("the quoted price has expired; it is read again when the option is added")
    return Candidate(
        offer=offer,
        expired=expired,
        in_itinerary=in_itinerary,
        fits_budget=offer.amount <= remaining,
        conflicts_with=tuple(item.id for item in conflicts),
        reasons=tuple(reasons),
    )


def rank(
    offers: list[Offer], *, items: list[Item], remaining_budget: Decimal, now: datetime
) -> tuple[list[Candidate], int]:
    """Available offers, best fit first, and how many were left out as unavailable.

    Order: not yet in the itinerary, then within the remaining budget, then free of
    schedule conflicts, then cheaper; the offer id breaks ties, so the order is stable.
    """
    candidates = [
        _candidate(offer, items, remaining_budget, now) for offer in offers if offer.available
    ]
    candidates.sort(
        key=lambda candidate: (
            candidate.in_itinerary,
            not candidate.fits_budget,
            bool(candidate.conflicts_with),
            candidate.offer.amount,
            candidate.offer.id,
        )
    )
    return candidates, len(offers) - len(candidates)
