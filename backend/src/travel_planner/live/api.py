"""``GET /api/trips/{id}/events``: a trip's change notices as server-sent events."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from travel_planner import access
from travel_planner.live.hub import CLOSE, Hub

router = APIRouter(tags=["live updates"])

# How long an EventSource waits before reconnecting after the stream ends.
RECONNECT_MILLISECONDS = 3000


def _event(name: str, data: dict[str, Any]) -> bytes:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


@router.get(
    "/trips/{trip_id}/events",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {"text/event-stream": {}},
            "description": (
                "`ready` first, then `trip.changed`, `item.changed`, `member.changed`, "
                "`booking.changed`, `document.changed` and `resync`, each a hint to refetch. "
                "`access_lost` ends the stream."
            ),
        },
        401: {"description": "Not signed in."},
        404: {"description": "No such trip, or the user does not participate in it."},
    },
)
async def trip_events(
    trip_id: uuid.UUID, request: Request, user: access.CurrentUser
) -> StreamingResponse:
    """Hints to refetch, never state (ADR-0008, ADR-0035).

    On ``ready``, and on every ``resync``, the client refetches what it shows; on any other
    event, what it names. A comment is sent every heartbeat so proxies keep the connection.
    """
    async with request.app.state.sessions() as session:
        await access.authorize(session, user, trip_id, access.Action.SUBSCRIBE)
    hub: Hub = request.app.state.hub
    heartbeat: float = request.app.state.settings.live_heartbeat_seconds

    async def stream() -> AsyncIterator[bytes]:
        # Subscribed before `ready`, so nothing committed after the client's refetch is missed.
        with hub.subscribe(trip_id) as subscription:
            yield f"retry: {RECONNECT_MILLISECONDS}\n".encode() + _event("ready", {})
            while True:
                notice = await subscription.next(heartbeat)
                if notice is CLOSE:
                    return
                # Signed out, expired or removed from the trip since the last check.
                if not await access.still_allowed(request, trip_id, access.Action.SUBSCRIBE):
                    yield _event("access_lost", {})
                    return
                yield b": heartbeat\n\n" if notice is None else _event(notice.type, notice.data)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
