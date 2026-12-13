"""Provider behavior: quotes, search, bookings and injected faults."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from provider_mock import catalog
from provider_mock.schemas import CreateBookingRequest, SearchRequest
from provider_mock.store import Store, Tx, from_iso, to_iso

CENT = Decimal("0.01")
OPERATIONS = frozenset(
    {"searchOffers", "getOffer", "createBooking", "getBooking", "getBookingByReference"}
)
BOOKING_FAILURE = {
    "code": "SUPPLIER_DECLINED",
    "message": "The supplier declined the booking request.",
}


class ProviderError(Exception):
    """An error response in the contract's ``Error`` format."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retry_after: int | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        self.headers = dict(headers or {})
        if retry_after is not None:
            self.headers["Retry-After"] = str(retry_after)


def money(amount: Decimal) -> dict[str, str]:
    return {"amount": f"{amount.quantize(CENT):f}", "currency": "USD"}


# --- Quotes -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Quote:
    revision: str
    price: Decimal
    available: bool
    valid_until: datetime


def _revision(offer_id: str, version: int) -> str:
    return f"quote-{offer_id}-v{version}"


def current_quote(tx: Tx, terms: catalog.OfferTerms, ttl_seconds: int) -> Quote:
    """The offer's current quote, issuing a new revision whenever its terms change.

    A revision changes with the price, availability or validity deadline (schedule and party
    size are part of the offer id). An expired quote that can still be offered is refreshed
    with a new revision and deadline; an unavailable one keeps its last revision.
    """
    override = tx.conn.execute(
        "SELECT price, available FROM offer_overrides WHERE offer_id = ?", (terms.id,)
    ).fetchone()
    price = terms.list_price
    available = terms.starts_at > tx.now
    if override is not None:
        if override["price"] is not None:
            price = Decimal(override["price"])
        if override["available"] is not None:
            available = available and bool(override["available"])

    row = tx.conn.execute(
        "SELECT version, price, available, valid_until FROM quotes WHERE offer_id = ?",
        (terms.id,),
    ).fetchone()
    version = 1
    if row is not None:
        stored = Quote(
            _revision(terms.id, row["version"]),
            Decimal(row["price"]),
            bool(row["available"]),
            from_iso(row["valid_until"]),
        )
        same_terms = stored.price == price and stored.available == available
        if same_terms and (tx.now < stored.valid_until or not available):
            return stored
        version = row["version"] + 1

    quote = Quote(
        _revision(terms.id, version), price, available, tx.now + timedelta(seconds=ttl_seconds)
    )
    tx.conn.execute(
        """
        INSERT INTO quotes (offer_id, version, price, available, valid_until)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (offer_id) DO UPDATE SET
            version = excluded.version,
            price = excluded.price,
            available = excluded.available,
            valid_until = excluded.valid_until
        """,
        (terms.id, version, str(price), int(available), to_iso(quote.valid_until)),
    )
    return quote


def offer_json(terms: catalog.OfferTerms, quote: Quote) -> dict[str, Any]:
    offer: dict[str, Any] = {
        "id": terms.id,
        "providerId": terms.provider_id,
        "category": terms.category,
        "title": terms.title,
        "description": terms.description,
        "destination": terms.destination,
    }
    if terms.origin is not None:
        offer["origin"] = terms.origin
    offer |= {
        "startsAt": terms.starts_at.isoformat(timespec="seconds"),
        "endsAt": terms.ends_at.isoformat(timespec="seconds"),
        "travelers": terms.travelers,
        "price": money(quote.price),
        "revision": quote.revision,
        "available": quote.available,
        "validUntil": to_iso(quote.valid_until),
        "restrictions": list(terms.restrictions),
    }
    return offer


def get_offer(store: Store, offer_id: str, ttl_seconds: int) -> dict[str, Any]:
    terms = catalog.offer_terms(offer_id)
    if terms is None:
        raise ProviderError(404, "NOT_FOUND", "No offer exists with this id.")
    with store.transaction() as tx:
        return offer_json(terms, current_quote(tx, terms, ttl_seconds))


# --- Faults -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Fault:
    mode: str
    delay_ms: int
    retry_after_seconds: int


def take_fault(tx: Tx, target: str) -> Fault | None:
    """Return the fault armed for ``target``, consuming one use if it is limited."""
    row = tx.conn.execute(
        "SELECT mode, delay_ms, retry_after_seconds, remaining FROM faults WHERE target = ?",
        (target,),
    ).fetchone()
    if row is None:
        return None
    if row["remaining"] is not None:
        if row["remaining"] <= 1:
            tx.conn.execute("DELETE FROM faults WHERE target = ?", (target,))
        else:
            tx.conn.execute(
                "UPDATE faults SET remaining = remaining - 1 WHERE target = ?", (target,)
            )
    return Fault(row["mode"], row["delay_ms"], row["retry_after_seconds"])


def apply_operation_fault(store: Store, operation: str) -> Fault | None:
    """Delay or fail an operation as armed through the control API.

    Runs before the operation and outside its transaction, so a delay never holds the
    database lock. Returns a ``hang_after_commit`` fault for the caller to apply after its
    commit.
    """
    with store.transaction() as tx:
        fault = take_fault(tx, f"operation:{operation}")
    if fault is None:
        return None
    if fault.mode == "hang_after_commit":
        return fault
    time.sleep(fault.delay_ms / 1000)
    if fault.mode == "unavailable":
        raise ProviderError(
            503,
            "PROVIDER_UNAVAILABLE",
            "The requested provider operation is temporarily unavailable.",
        )
    if fault.mode == "rate_limited":
        raise ProviderError(
            429,
            "RATE_LIMITED",
            "The provider rate limit was reached.",
            retry_after=fault.retry_after_seconds,
        )
    return None


# --- Search -----------------------------------------------------------------------------

_SUPPLIER_FAILURES = {
    "unavailable": ("PROVIDER_UNAVAILABLE", "did not complete the search"),
    "timeout": ("PROVIDER_TIMEOUT", "did not respond in time"),
    "rate_limited": ("RATE_LIMITED", "rejected the search because of its rate limit"),
}


def search(store: Store, request: SearchRequest, ttl_seconds: int) -> dict[str, Any]:
    if request.provider_id is None:
        suppliers = [s for s in catalog.SUPPLIERS.values() if request.category in s.categories]
    else:
        supplier = catalog.SUPPLIERS.get(request.provider_id)
        if supplier is None:
            raise ProviderError(400, "BAD_REQUEST", f"Unknown providerId '{request.provider_id}'.")
        if request.category not in supplier.categories:
            raise ProviderError(
                400,
                "BAD_REQUEST",
                f"Supplier '{supplier.id}' does not offer {request.category} options.",
            )
        suppliers = [supplier]

    with store.transaction() as tx:
        faults = {s.id: take_fault(tx, f"supplier:{s.id}") for s in suppliers}

    # Supplier latency is simulated outside any transaction.
    warnings: list[dict[str, str]] = []
    retry_after = 1
    for supplier in suppliers:
        fault = faults[supplier.id]
        if fault is None:
            continue
        time.sleep(fault.delay_ms / 1000)
        if fault.mode in _SUPPLIER_FAILURES:
            code, reason = _SUPPLIER_FAILURES[fault.mode]
            warnings.append(
                {"providerId": supplier.id, "code": code, "message": f"{supplier.name} {reason}."}
            )
            retry_after = max(retry_after, fault.retry_after_seconds)

    succeeded = [s.id for s in suppliers if not any(w["providerId"] == s.id for w in warnings)]
    if not succeeded:
        if len(suppliers) == 1 and warnings[0]["code"] == "RATE_LIMITED":
            raise ProviderError(
                429, "RATE_LIMITED", "The provider rate limit was reached.", retry_after=retry_after
            )
        raise ProviderError(
            503,
            "PROVIDER_UNAVAILABLE",
            "No queried supplier completed the search.",
            details={"warnings": warnings},
        )

    terms_found = catalog.search(
        request.category,
        request.destination,
        request.origin,
        request.starts_on,
        request.ends_on,
        request.travelers,
        succeeded,
    )
    with store.transaction() as tx:
        offers = [
            offer_json(terms, current_quote(tx, terms, ttl_seconds))
            for terms in terms_found
            if terms.starts_at > tx.now
        ]
        searched_at = tx.now
    return {
        "offers": offers,
        "partial": bool(warnings),
        "warnings": warnings,
        "searchedAt": to_iso(searched_at),
    }


# --- Bookings ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    status: str
    pending_seconds: int | None
    resolves_to: str


def _take_outcome(tx: Tx) -> Outcome:
    row = tx.conn.execute(
        "SELECT status, pending_seconds, resolves_to, remaining FROM booking_outcome WHERE id = 1"
    ).fetchone()
    if row is None:
        return Outcome("confirmed", None, "confirmed")
    if row["remaining"] is not None:
        if row["remaining"] <= 1:
            tx.conn.execute("DELETE FROM booking_outcome WHERE id = 1")
        else:
            tx.conn.execute("UPDATE booking_outcome SET remaining = remaining - 1 WHERE id = 1")
    return Outcome(row["status"], row["pending_seconds"], row["resolves_to"])


def load_booking(tx: Tx, booking_id: str, caller: str | None = None) -> dict[str, Any] | None:
    """Read a booking, first applying a scheduled pending outcome whose time has come."""
    row = tx.conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    if row is None or (caller is not None and row["caller"] != caller):
        return None
    if (
        row["status"] == "pending"
        and row["resolves_at"] is not None
        and tx.now >= from_iso(row["resolves_at"])
    ):
        tx.conn.execute(
            """
            UPDATE bookings SET status = resolves_to, updated_at = resolves_at, resolves_at = NULL
            WHERE id = ?
            """,
            (booking_id,),
        )
        row = tx.conn.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
    booking: dict[str, Any] = {
        "id": row["id"],
        "clientReference": row["client_reference"],
        "offer": json.loads(row["offer"]),
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }
    if row["status"] == "failed":
        booking["failure"] = dict(BOOKING_FAILURE)
    return booking


def booking_id_for_reference(tx: Tx, caller: str, client_reference: str) -> str | None:
    row = tx.conn.execute(
        "SELECT id FROM bookings WHERE caller = ? AND client_reference = ?",
        (caller, client_reference),
    ).fetchone()
    return None if row is None else str(row["id"])


def create_booking(
    tx: Tx, caller: str, idempotency_key: str, request: CreateBookingRequest, ttl_seconds: int
) -> tuple[dict[str, Any], bool]:
    """Accept a booking or replay a previous acceptance. Returns (booking, created).

    Only accepted requests record their idempotency key. A rejected request creates nothing,
    so retrying it with the same key is evaluated again against the current offer.
    """
    fingerprint = request.fingerprint()
    previous = tx.conn.execute(
        "SELECT request_hash, booking_id FROM idempotency_keys WHERE caller = ? AND key = ?",
        (caller, idempotency_key),
    ).fetchone()
    if previous is not None:
        if previous["request_hash"] != fingerprint:
            raise ProviderError(
                409,
                "IDEMPOTENCY_CONFLICT",
                "This key was already used with a different request body.",
            )
        replay = load_booking(tx, previous["booking_id"], caller)
        if replay is None:  # pragma: no cover - guaranteed by the foreign key
            raise RuntimeError("idempotency record without booking")
        return replay, False

    if booking_id_for_reference(tx, caller, request.client_reference) is not None:
        raise ProviderError(
            409,
            "REFERENCE_CONFLICT",
            "This client reference belongs to an existing booking request.",
        )

    terms = catalog.offer_terms(request.offer_id)
    if terms is None:
        raise ProviderError(404, "NOT_FOUND", "No offer exists with this id.")
    quote = current_quote(tx, terms, ttl_seconds)
    if not quote.available:
        raise ProviderError(409, "OFFER_UNAVAILABLE", "The offer is no longer available.")
    if (
        quote.revision != request.expected_offer_revision
        or quote.price != Decimal(request.expected_price.amount)
        or tx.now >= quote.valid_until
    ):
        raise ProviderError(
            409,
            "OFFER_CHANGED",
            "Price, quote revision, or quote validity changed; review the latest offer.",
            details={
                "currentRevision": quote.revision,
                "currentPrice": money(quote.price),
                "validUntil": to_iso(quote.valid_until),
            },
        )

    outcome = _take_outcome(tx)
    booking_id = f"booking-{uuid.uuid4().hex[:16]}"
    resolves_at = None
    if outcome.status == "pending" and outcome.pending_seconds is not None:
        resolves_at = to_iso(tx.now + timedelta(seconds=outcome.pending_seconds))
    tx.conn.execute(
        """
        INSERT INTO bookings (
            id, caller, client_reference, offer, status,
            resolves_at, resolves_to, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            booking_id,
            caller,
            request.client_reference,
            json.dumps(offer_json(terms, quote)),
            outcome.status,
            resolves_at,
            outcome.resolves_to if outcome.status == "pending" else None,
            to_iso(tx.now),
            to_iso(tx.now),
        ),
    )
    tx.conn.execute(
        """
        INSERT INTO idempotency_keys (caller, key, request_hash, booking_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (caller, idempotency_key, fingerprint, booking_id, to_iso(tx.now)),
    )
    created = load_booking(tx, booking_id, caller)
    if created is None:  # pragma: no cover - inserted above in the same transaction
        raise RuntimeError("booking vanished inside its transaction")
    return created, True
