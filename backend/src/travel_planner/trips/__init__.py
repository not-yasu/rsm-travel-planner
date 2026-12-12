"""Trips and their itineraries, shared by their participants (US-01, US-04, US-06)."""

from fastapi import APIRouter

from travel_planner.trips import api, items_api

router = APIRouter()
router.include_router(api.router)
router.include_router(items_api.router)

__all__ = ["router"]
