"""What a document shows, frozen as JSON when it is requested (US-10).

The snapshot holds everything the PDF needs, so rendering never reads the trip again
and later edits cannot change a document.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from travel_planner import bookings, trips
from travel_planner.money import format_amount


def build(
    plan: trips.Plan,
    budget: bookings.Budget,
    attempts: list[bookings.Attempt],
    taken_at: datetime,
) -> dict[str, Any]:
    remaining = budget.remaining
    return {
        "taken_at": taken_at.isoformat(),
        "trip": {
            "id": str(plan.trip_id),
            "name": plan.name,
            "destinations": plan.destinations,
            "start_date": plan.start_date.isoformat(),
            "end_date": plan.end_date.isoformat(),
            "travelers": plan.travelers,
            "budget": format_amount(plan.budget),
            "version": plan.version,
        },
        "items": [
            {
                "id": str(line.item.id),
                "title": line.item.title,
                "category": line.item.category,
                "origin": line.item.origin,
                "destination": line.item.destination,
                "starts_at": line.item.starts_at.isoformat(),
                "ends_at": line.item.ends_at.isoformat(),
                "travelers": line.item.travelers,
                "amount": format_amount(line.amount),
                "status": line.status,
                "booking_status": line.booking_status,
                "quote_valid_until": line.item.valid_until.isoformat(),
                "quote_expired": line.quote_expired,
            }
            for line in budget.lines
        ],
        "totals": {
            "confirmed": format_amount(budget.total("confirmed")),
            "in_progress": format_amount(budget.total("in_progress")),
            "estimated": format_amount(budget.total("estimate")),
            "total": format_amount(budget.total()),
            "remaining": format_amount(remaining) if remaining >= 0 else None,
            "over_budget_by": format_amount(-remaining) if remaining < 0 else None,
            "used_percent": str(budget.used_percent),
            "per_traveler": [format_amount(share) for share in budget.per_traveler],
        },
        "bookings": [
            {
                "item_id": str(attempt.item_id),
                "title": attempt.title,
                "attempt": attempt.attempt,
                "status": attempt.status,
                "price": format_amount(attempt.accepted_price),
                "client_reference": attempt.client_reference,
                "provider_booking_id": attempt.provider_booking_id,
                "failure": attempt.failure_message,
                "needs_review": attempt.needs_review,
            }
            for attempt in attempts
        ],
        "rules": list(bookings.RULES),
    }


def fingerprint(snapshot: dict[str, Any]) -> str:
    """SHA-256 of what the snapshot shows, whatever moment it was taken at."""
    content = {key: value for key, value in snapshot.items() if key != "taken_at"}
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode()).hexdigest()
