"""Trips and their itineraries, shared by their participants (US-01, US-04, US-06)."""

from fastapi import APIRouter

from travel_planner.trips import api, items_api
from travel_planner.trips.items import ItemView, Itinerary, get_itinerary
from travel_planner.trips.itinerary import Item, conflicts_with
from travel_planner.trips.service import Trip, get_trip

router = APIRouter()
router.include_router(api.router)
router.include_router(items_api.router)

__all__ = [
    "Item",
    "ItemView",
    "Itinerary",
    "Trip",
    "conflicts_with",
    "get_itinerary",
    "get_trip",
    "router",
]
