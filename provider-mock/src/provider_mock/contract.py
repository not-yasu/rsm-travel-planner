"""Routes of the public provider contract (docs/assignment/openAPI.json), served under /v1."""

from __future__ import annotations

import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse

from provider_mock import service
from provider_mock.schemas import CreateBookingRequest, SearchRequest
from provider_mock.service import ProviderError
from provider_mock.web import Caller, SettingsDep, StoreDep, require_caller

router = APIRouter()

IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]

_NOT_VISIBLE = "No visible record exists for the supplied identifier at lookup time."


@router.post("/offers/search", dependencies=[Depends(require_caller)])
def search_offers(body: SearchRequest, store: StoreDep, settings: SettingsDep) -> JSONResponse:
    service.apply_operation_fault(store, "searchOffers")
    return JSONResponse(service.search(store, body, settings.quote_ttl_seconds))


@router.get("/offers/{offer_id}", dependencies=[Depends(require_caller)])
def get_offer(offer_id: str, store: StoreDep, settings: SettingsDep) -> JSONResponse:
    service.apply_operation_fault(store, "getOffer")
    return JSONResponse(service.get_offer(store, offer_id, settings.quote_ttl_seconds))


@router.post("/bookings")
def create_booking(
    body: CreateBookingRequest,
    idempotency_key: IdempotencyKey,
    caller: Caller,
    store: StoreDep,
    settings: SettingsDep,
) -> JSONResponse:
    fault = service.apply_operation_fault(store, "createBooking")
    with store.transaction() as tx:
        booking, created = service.create_booking(
            tx, caller, idempotency_key, body, settings.quote_ttl_seconds
        )
    if fault is not None:
        # hang_after_commit: the booking is committed, but the response arrives late enough
        # for the client to give up, so the client cannot tell whether it was accepted.
        time.sleep(fault.delay_ms / 1000)
    return JSONResponse(booking, status_code=201 if created else 200)


@router.get("/bookings/by-reference/{client_reference}")
def get_booking_by_reference(
    client_reference: str, caller: Caller, store: StoreDep
) -> JSONResponse:
    service.apply_operation_fault(store, "getBookingByReference")
    with store.transaction() as tx:
        booking_id = service.booking_id_for_reference(tx, caller, client_reference)
        booking = None if booking_id is None else service.load_booking(tx, booking_id, caller)
    if booking is None:
        raise ProviderError(404, "NOT_FOUND", _NOT_VISIBLE)
    return JSONResponse(booking)


@router.get("/bookings/{booking_id}")
def get_booking(booking_id: str, caller: Caller, store: StoreDep) -> JSONResponse:
    service.apply_operation_fault(store, "getBooking")
    with store.transaction() as tx:
        booking = service.load_booking(tx, booking_id, caller)
    if booking is None:
        raise ProviderError(404, "NOT_FOUND", _NOT_VISIBLE)
    return JSONResponse(booking)
