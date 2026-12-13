"""Trips and their itineraries, shared by their participants (US-01, US-04, US-06)."""

from fastapi import APIRouter

from travel_planner.trips import api, items_api
from travel_planner.trips.api import UserRef
from travel_planner.trips.items import (
    ItemView,
    Itinerary,
    Plan,
    accept_terms,
    find_item,
    get_itinerary,
    hold_item,
    plan,
    release_item,
)
from travel_planner.trips.itinerary import Item, conflicts_with
from travel_planner.trips.service import Trip, get_trip, list_trips

router = APIRouter()
router.include_router(api.router)
router.include_router(items_api.router)

__all__ = [
    "Item",
    "ItemView",
    "Itinerary",
    "Plan",
    "Trip",
    "UserRef",
    "accept_terms",
    "conflicts_with",
    "find_item",
    "get_itinerary",
    "get_trip",
    "hold_item",
    "list_trips",
    "plan",
    "release_item",
    "router",
]
