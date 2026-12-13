"""Control API for reproducing scenarios: clock, faults, booking outcomes, offer changes.

It is outside the public contract and the application never calls it. Requests need the
``X-Control-Token`` header; the API is disabled unless PROVIDER_MOCK_CONTROL_TOKEN is set.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from provider_mock import catalog, service, store
from provider_mock.schemas import Amount
from provider_mock.service import ProviderError
from provider_mock.web import SettingsDep, StoreDep, require_control

router = APIRouter(dependencies=[Depends(require_control)])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClockUpdate(_Body):
    now: AwareDatetime
    frozen: bool = False


class ClockAdvance(_Body):
    seconds: Annotated[int, Field(ge=0, le=366 * 24 * 3600)]


class _FaultSpec(_Body):
    delay_ms: int = Field(default=0, ge=0, le=120_000, alias="delayMs")
    retry_after_seconds: int = Field(default=1, ge=1, le=3600, alias="retryAfterSeconds")
    times: int | None = Field(default=None, ge=1)


class SupplierFault(_FaultSpec):
    mode: Literal["unavailable", "timeout", "rate_limited", "slow"]


class OperationFault(_FaultSpec):
    mode: Literal["unavailable", "rate_limited", "slow", "hang_after_commit"]


class BookingOutcome(_Body):
    status: Literal["confirmed", "failed", "pending"]
    pending_seconds: int | None = Field(default=None, ge=1, alias="pendingSeconds")
    resolves_to: Literal["confirmed", "failed"] = Field(default="confirmed", alias="resolvesTo")
    times: int | None = Field(default=None, ge=1)


class OfferChange(_Body):
    price: Amount | None = None
    available: bool | None = None


class Resolution(_Body):
    status: Literal["confirmed", "failed"]


def _clock(db: store.Store) -> dict[str, Any]:
    with db.transaction() as tx:
        return {"now": store.to_iso(tx.now), "frozen": store.clock_is_frozen(tx)}


@router.get("/state")
def state(db: StoreDep) -> dict[str, Any]:
    with db.transaction() as tx:
        faults = [
            {
                "target": row["target"],
                "mode": row["mode"],
                "delayMs": row["delay_ms"],
                "retryAfterSeconds": row["retry_after_seconds"],
                "times": row["remaining"],
            }
            for row in tx.conn.execute("SELECT * FROM faults ORDER BY target")
        ]
        outcome = tx.conn.execute("SELECT * FROM booking_outcome WHERE id = 1").fetchone()
        overrides = [
            {
                "offerId": row["offer_id"],
                "price": row["price"],
                "available": None if row["available"] is None else bool(row["available"]),
            }
            for row in tx.conn.execute("SELECT * FROM offer_overrides ORDER BY offer_id")
        ]
        bookings = {
            row["status"]: row["count"]
            for row in tx.conn.execute(
                "SELECT status, COUNT(*) AS count FROM bookings GROUP BY status"
            )
        }
        return {
            "clock": {"now": store.to_iso(tx.now), "frozen": store.clock_is_frozen(tx)},
            "faults": faults,
            "bookingOutcome": None
            if outcome is None
            else {
                "status": outcome["status"],
                "pendingSeconds": outcome["pending_seconds"],
                "resolvesTo": outcome["resolves_to"],
                "times": outcome["remaining"],
            },
            "offerOverrides": overrides,
            "bookings": bookings,
        }


@router.put("/clock")
def set_clock(body: ClockUpdate, db: StoreDep) -> dict[str, Any]:
    with db.transaction() as tx:
        store.set_clock(tx, body.now, frozen=body.frozen)
    return _clock(db)


@router.post("/clock/advance")
def advance_clock(body: ClockAdvance, db: StoreDep) -> dict[str, Any]:
    with db.transaction() as tx:
        store.advance_clock(tx, body.seconds)
    return _clock(db)


def _arm(db: store.Store, target: str, mode: str, spec: _FaultSpec) -> dict[str, Any]:
    with db.transaction() as tx:
        tx.conn.execute(
            """
            INSERT OR REPLACE INTO faults (target, mode, delay_ms, retry_after_seconds, remaining)
            VALUES (?, ?, ?, ?, ?)
            """,
            (target, mode, spec.delay_ms, spec.retry_after_seconds, spec.times),
        )
    return {
        "target": target,
        "mode": mode,
        "delayMs": spec.delay_ms,
        "retryAfterSeconds": spec.retry_after_seconds,
        "times": spec.times,
    }


@router.put("/suppliers/{supplier_id}/fault")
def set_supplier_fault(supplier_id: str, body: SupplierFault, db: StoreDep) -> dict[str, Any]:
    if supplier_id not in catalog.SUPPLIERS:
        raise ProviderError(404, "NOT_FOUND", f"Unknown supplier '{supplier_id}'.")
    return _arm(db, f"supplier:{supplier_id}", body.mode, body)


@router.put("/operations/{operation_id}/fault")
def set_operation_fault(operation_id: str, body: OperationFault, db: StoreDep) -> dict[str, Any]:
    if operation_id not in service.OPERATIONS:
        raise ProviderError(404, "NOT_FOUND", f"Unknown operation '{operation_id}'.")
    if body.mode == "hang_after_commit" and operation_id != "createBooking":
        raise ProviderError(400, "BAD_REQUEST", "hang_after_commit applies to createBooking only.")
    return _arm(db, f"operation:{operation_id}", body.mode, body)


@router.delete("/faults", status_code=204)
def clear_faults(db: StoreDep) -> Response:
    with db.transaction() as tx:
        tx.conn.execute("DELETE FROM faults")
    return Response(status_code=204)


@router.put("/booking-outcome")
def set_booking_outcome(body: BookingOutcome, db: StoreDep) -> dict[str, Any]:
    with db.transaction() as tx:
        tx.conn.execute(
            """
            INSERT OR REPLACE INTO booking_outcome
                (id, status, pending_seconds, resolves_to, remaining)
            VALUES (1, ?, ?, ?, ?)
            """,
            (body.status, body.pending_seconds, body.resolves_to, body.times),
        )
    return body.model_dump(by_alias=True)


@router.delete("/booking-outcome", status_code=204)
def clear_booking_outcome(db: StoreDep) -> Response:
    with db.transaction() as tx:
        tx.conn.execute("DELETE FROM booking_outcome")
    return Response(status_code=204)


def _terms(offer_id: str) -> catalog.OfferTerms:
    terms = catalog.offer_terms(offer_id)
    if terms is None:
        raise ProviderError(404, "NOT_FOUND", "No offer exists with this id.")
    return terms


@router.put("/offers/{offer_id}")
def change_offer(
    offer_id: str, body: OfferChange, db: StoreDep, settings: SettingsDep
) -> dict[str, Any]:
    """Change an offer's price or availability; the next quote gets a new revision."""
    terms = _terms(offer_id)
    if body.price is None and body.available is None:
        raise ProviderError(400, "BAD_REQUEST", "Provide price, available or both.")
    with db.transaction() as tx:
        tx.conn.execute(
            """
            INSERT INTO offer_overrides (offer_id, price, available) VALUES (?, ?, ?)
            ON CONFLICT (offer_id) DO UPDATE SET
                price = coalesce(excluded.price, offer_overrides.price),
                available = coalesce(excluded.available, offer_overrides.available)
            """,
            (offer_id, body.price, None if body.available is None else int(body.available)),
        )
        return service.offer_json(
            terms, service.current_quote(tx, terms, settings.quote_ttl_seconds)
        )


@router.delete("/offers/{offer_id}")
def restore_offer(offer_id: str, db: StoreDep, settings: SettingsDep) -> dict[str, Any]:
    terms = _terms(offer_id)
    with db.transaction() as tx:
        tx.conn.execute("DELETE FROM offer_overrides WHERE offer_id = ?", (offer_id,))
        return service.offer_json(
            terms, service.current_quote(tx, terms, settings.quote_ttl_seconds)
        )


@router.post("/bookings/{booking_id}/resolve")
def resolve_booking(booking_id: str, body: Resolution, db: StoreDep) -> dict[str, Any]:
    """Give a pending booking its final outcome. Final outcomes never change."""
    with db.transaction() as tx:
        booking = service.load_booking(tx, booking_id)
        if booking is None:
            raise ProviderError(404, "NOT_FOUND", "No booking exists with this id.")
        if booking["status"] != "pending":
            raise ProviderError(
                409,
                "BOOKING_NOT_PENDING",
                f"The booking is already {booking['status']}; final outcomes do not change.",
            )
        tx.conn.execute(
            """
            UPDATE bookings SET status = ?, updated_at = ?, resolves_at = NULL, resolves_to = NULL
            WHERE id = ?
            """,
            (body.status, store.to_iso(tx.now), booking_id),
        )
        resolved = service.load_booking(tx, booking_id)
    return resolved or {}


@router.post("/reset", status_code=204)
def reset(db: StoreDep) -> Response:
    """Delete all bookings, idempotency records, quotes, overrides and faults."""
    db.reset()
    return Response(status_code=204)
