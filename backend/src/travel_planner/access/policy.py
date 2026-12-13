"""The permission matrix (ADR-0017): which trip role may do what. Pure, no I/O."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    VIEWER = "viewer"
    EDITOR = "editor"
    ORGANIZER = "organizer"


class Action(StrEnum):
    READ_TRIP = "read the trip"
    SEARCH = "search options and use the assistant"
    SUBSCRIBE = "subscribe to live updates"
    DOWNLOAD_DOCUMENTS = "download documents"
    EDIT_ITINERARY = "edit the itinerary"
    REQUEST_BOOKINGS = "request bookings"
    GENERATE_DOCUMENTS = "generate documents"
    EDIT_TRIP = "edit the destinations, dates and budget"
    MANAGE_MEMBERS = "manage participants"


# Editors inherit what viewers can do; organizers inherit both.
_RANK = {Role.VIEWER: 0, Role.EDITOR: 1, Role.ORGANIZER: 2}

MINIMUM_ROLE = {
    Action.READ_TRIP: Role.VIEWER,
    Action.SEARCH: Role.VIEWER,
    Action.SUBSCRIBE: Role.VIEWER,
    Action.DOWNLOAD_DOCUMENTS: Role.VIEWER,
    Action.EDIT_ITINERARY: Role.EDITOR,
    Action.REQUEST_BOOKINGS: Role.EDITOR,
    Action.GENERATE_DOCUMENTS: Role.EDITOR,
    Action.EDIT_TRIP: Role.ORGANIZER,
    Action.MANAGE_MEMBERS: Role.ORGANIZER,
}


def allows(role: Role, action: Action) -> bool:
    return _RANK[role] >= _RANK[MINIMUM_ROLE[action]]
