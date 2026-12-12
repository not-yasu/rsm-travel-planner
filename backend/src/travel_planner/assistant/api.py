"""HTTP surface of the assistant: one message in, a server-sent event stream out (US-11)."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from travel_planner import access
from travel_planner.access import Action, CurrentUser
from travel_planner.assistant.conversation import Assistant, Event, Turn
from travel_planner.problems import Problem


class TurnIn(BaseModel):
    role: Literal["user", "assistant"]
    text: Annotated[str, Field(min_length=1, max_length=16000)]


class MessageIn(BaseModel):
    message: Annotated[str, Field(min_length=1, max_length=4000)]
    # Earlier turns of this conversation, oldest first, as the client kept them. The
    # server stores no conversation (ADR-0034).
    history: Annotated[list[TurnIn], Field(max_length=40)] = []

    @model_validator(mode="after")
    def _alternates(self) -> MessageIn:
        for index, turn in enumerate(self.history):
            if turn.role != ("user" if index % 2 == 0 else "assistant"):
                raise ValueError(
                    "history must alternate user and assistant turns, starting with the user"
                )
        if len(self.history) % 2:
            raise ValueError("history must end with an assistant turn")
        return self


def _sse(event: Event) -> bytes:
    return f"event: {event.name}\ndata: {json.dumps(event.data, default=str)}\n\n".encode()


async def _stream(events: AsyncIterator[Event]) -> AsyncIterator[bytes]:
    async for event in events:
        yield _sse(event)


router = APIRouter(tags=["assistant"])

_errors: dict[int | str, dict[str, Any]] = {
    401: {"description": "No valid session."},
    404: {"description": "No such trip, or the user does not participate in it."},
    503: {"description": "The assistant is not configured."},
}


@router.post(
    "/trips/{trip_id}/assistant/messages",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Server-sent events: text, tool_call, tool_result, then done or error.",
            "content": {"text/event-stream": {}},
        },
        **_errors,
    },
)
async def send_message(
    trip_id: uuid.UUID, body: MessageIn, user: CurrentUser, request: Request
) -> StreamingResponse:
    """Ask the read-only assistant about the trip. It can search and read what the user can;
    it cannot change the itinerary or request bookings (US-11, US-12)."""
    async with request.app.state.sessions() as session:
        await access.authorize(session, user, trip_id, Action.SEARCH)
    assistant: Assistant | None = request.app.state.assistant
    if assistant is None:
        raise Problem(
            503,
            "The assistant is not configured on this server: ANTHROPIC_API_KEY is not set.",
            code="assistant_not_configured",
        )
    history = [Turn(role=turn.role, text=turn.text) for turn in body.history]
    return StreamingResponse(
        _stream(assistant.converse(user, trip_id, body.message, history)),
        media_type="text/event-stream",
        # Delivered as written: no caching, no buffering by a proxy.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
