"""The assistant's loop: Claude answers, calling the MCP server's tools as the user (US-11).

One message in, a stream of events out (ADR-0019): text as it is written, each tool call
and whether it worked, then ``done`` or ``error``. The loop owns every limit: rounds of
tool calls, the time a whole answer may take and the output per turn. An answer that hits
one ends with an ``error`` event, so a partial answer is never presented as complete.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

import anthropic
import httpx2
import structlog
from anthropic.types.beta import BetaMessage, BetaToolUseBlock
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult
from starlette.types import ASGIApp

from travel_planner.access import User
from travel_planner.assistant.prompt import SYSTEM_PROMPT
from travel_planner.assistant.tokens import Tokens

log = structlog.get_logger(__name__)

# Chat-length answers; hitting it ends the answer as incomplete instead of running on.
MAX_TOKENS = 16000
# On a refusal the API retries the same request on a fallback model it chooses.
_BETAS = ["server-side-fallback-2026-07-01"]
# The MCP server is reached in this process, through the app's own /mcp route.
_MCP_URL = "http://travel-planner.internal/mcp/"

EventName = Literal["text", "tool_call", "tool_result", "done", "error"]


@dataclass(frozen=True, slots=True)
class Event:
    name: EventName
    data: dict[str, Any]


class Model(Protocol):
    """One turn of the model: text deltas as they arrive, then the whole message.

    Tests replace it with a scripted model that drives the real loop (ADR-0021).
    """

    def turn(self, request: dict[str, Any]) -> AsyncIterator[str | BetaMessage]: ...


class AnthropicModel:
    def __init__(self, client: anthropic.AsyncAnthropic) -> None:
        self._client = client

    async def turn(self, request: dict[str, Any]) -> AsyncIterator[str | BetaMessage]:
        async with self._client.beta.messages.stream(**request) as stream:
            async for event in stream:
                if event.type == "text":
                    yield event.text
            yield await stream.get_final_message()

    async def aclose(self) -> None:
        await self._client.close()


@dataclass(frozen=True, slots=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(slots=True)
class _Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    tool_calls: list[str] = field(default_factory=list)

    def add(self, message: BetaMessage) -> None:
        usage = message.usage
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.cache_read_input_tokens += usage.cache_read_input_tokens or 0
        self.cache_creation_input_tokens += usage.cache_creation_input_tokens or 0

    def summary(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
        }


def _error(code: str, message: str) -> Event:
    return Event("error", {"code": code, "message": message})


def _leaf(error: BaseException) -> BaseException:
    """The first error inside task-group wrappers: the MCP client runs in task groups."""
    while isinstance(error, BaseExceptionGroup) and error.exceptions:
        error = error.exceptions[0]
    return error


class _Stop(Exception):  # noqa: N818 - control flow, not a failure
    def __init__(self, event: Event) -> None:
        super().__init__(event.data)
        self.event = event


class Assistant:
    def __init__(
        self,
        *,
        app: ASGIApp,
        model: Model,
        tokens: Tokens,
        model_name: str,
        effort: str,
        max_tool_rounds: int,
        timeout_seconds: float,
    ) -> None:
        self._app = app
        self._model = model
        self._tokens = tokens
        self._model_name = model_name
        self._effort = effort
        self._max_tool_rounds = max_tool_rounds
        self._timeout = timeout_seconds

    async def converse(
        self, user: User, trip_id: uuid.UUID, message: str, history: Sequence[Turn]
    ) -> AsyncIterator[Event]:
        """Answer one message. The caller has checked that the user may use the assistant
        on this trip; every tool checks the user's permissions again."""
        events: asyncio.Queue[Event | None] = asyncio.Queue()

        async def produce() -> None:
            usage = _Usage()
            outcome = "done"
            try:
                async with asyncio.timeout(self._timeout):
                    await self._answer(user, trip_id, message, history, usage, events.put)
            except Exception as error:  # every failure ends the stream with an error event
                failure = self._failure(_leaf(error))
                outcome = str(failure.data["code"])
                await events.put(failure)
            finally:
                log.info(
                    "assistant.answer",
                    user_id=str(user.id),
                    trip_id=str(trip_id),
                    outcome=outcome,
                    tool_calls=usage.tool_calls,
                    **usage.summary(),
                )
                await events.put(None)

        task = asyncio.create_task(produce())
        try:
            while (event := await events.get()) is not None:
                yield event
        finally:
            # The client went away, or the stream ended: nothing keeps running for it.
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def _failure(self, error: BaseException) -> Event:
        if isinstance(error, _Stop):
            return error.event
        if isinstance(error, TimeoutError):
            return _error(
                "timeout",
                f"The assistant took longer than {self._timeout:g} seconds and was stopped. "
                "Its answer is incomplete.",
            )
        if isinstance(error, anthropic.APIStatusError | anthropic.APIConnectionError):
            status = getattr(error, "status_code", None)
            log.warning("assistant.model_unavailable", status=status, error=str(error))
            return _error(
                "model_unavailable",
                "The AI model could not be reached"
                + (f" (status {status})" if status else "")
                + ". Nothing was changed; try again later.",
            )
        log.exception("assistant.failed", exc_info=error)
        return _error(
            "assistant_failed", "The assistant failed unexpectedly. Its answer is incomplete."
        )

    @asynccontextmanager
    async def _tools(self, user: User) -> AsyncIterator[ClientSession]:
        """An MCP session as ``user``, over HTTP to this process's own /mcp route."""
        token = self._tokens.issue(user.id)
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self._app),
                headers={"Authorization": f"Bearer {token}"},
                timeout=self._timeout,
            ) as http,
            streamable_http_client(_MCP_URL, http_client=http) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    def _request(self, tools: list[dict[str, Any]], messages: list[Any]) -> dict[str, Any]:
        return {
            "model": self._model_name,
            "max_tokens": MAX_TOKENS,
            # Tools render before the system prompt: this breakpoint caches both, the
            # stable prefix every conversation shares.
            "system": [
                {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
            ],
            "tools": tools,
            "messages": messages,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self._effort},
            # Caches the conversation so far, so each round re-reads it from the cache.
            "cache_control": {"type": "ephemeral"},
            "betas": _BETAS,
            "fallbacks": "default",
        }

    async def _answer(
        self,
        user: User,
        trip_id: uuid.UUID,
        message: str,
        history: Sequence[Turn],
        usage: _Usage,
        emit: Callable[[Event], Awaitable[None]],
    ) -> None:
        async with self._tools(user) as session:
            listed = await session.list_tools()
            tools = [
                {
                    "name": tool.name,
                    "description": tool.description or "",
                    "input_schema": tool.input_schema,
                }
                for tool in listed.tools
            ]
            context = (
                f"This conversation is about the trip with id {trip_id}. "
                f"Today is {datetime.now(UTC).date().isoformat()} (UTC)."
            )
            messages: list[Any] = [{"role": turn.role, "content": turn.text} for turn in history]
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": context},
                        {"type": "text", "text": message},
                    ],
                }
            )
            rounds = 0
            while True:
                reply: BetaMessage | None = None
                async for part in self._model.turn(self._request(tools, messages)):
                    if isinstance(part, str):
                        await emit(Event("text", {"text": part}))
                    else:
                        reply = part
                if reply is None:  # pragma: no cover - a turn always ends with its message
                    raise RuntimeError("the model's turn ended without a message")
                usage.add(reply)
                # Unchanged, thinking and fallback blocks included, as the API requires.
                messages.append({"role": "assistant", "content": reply.content})
                calls = [block for block in reply.content if isinstance(block, BetaToolUseBlock)]
                if reply.stop_reason == "refusal":
                    raise _Stop(_error("refused", "The assistant declined to answer this."))
                if reply.stop_reason == "max_tokens":
                    raise _Stop(_error("incomplete", "The answer was cut off before it ended."))
                if reply.stop_reason == "pause_turn":
                    continue
                if reply.stop_reason != "tool_use" or not calls:
                    await emit(
                        Event("done", {"tool_calls": len(usage.tool_calls), **usage.summary()})
                    )
                    return
                if rounds == self._max_tool_rounds:
                    raise _Stop(
                        _error(
                            "too_many_steps",
                            f"The assistant needed more than {self._max_tool_rounds} rounds "
                            "of tool calls and was stopped. Its answer is incomplete.",
                        )
                    )
                rounds += 1
                for call in calls:
                    usage.tool_calls.append(call.name)
                    await emit(
                        Event("tool_call", {"id": call.id, "name": call.name, "input": call.input})
                    )
                results = await asyncio.gather(*(self._call(session, call) for call in calls))
                for call, result in zip(calls, results, strict=True):
                    await emit(
                        Event(
                            "tool_result",
                            {
                                "id": call.id,
                                "name": call.name,
                                "ok": not result["is_error"],
                                "error": result["content"] if result["is_error"] else None,
                            },
                        )
                    )
                # All results in one message, as the API expects for parallel calls.
                messages.append({"role": "user", "content": results})

    @staticmethod
    async def _call(session: ClientSession, call: BetaToolUseBlock) -> dict[str, Any]:
        """The tool's result, as data for the model. A failure is reported, never hidden."""
        arguments = call.input if isinstance(call.input, dict) else {}
        try:
            result = await session.call_tool(call.name, arguments)
        except MCPError as error:
            return {
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": f"The tool could not be run: {error}",
                "is_error": True,
            }
        if not isinstance(result, CallToolResult):
            return {
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": "The tool returned no result.",
                "is_error": True,
            }
        text = "\n".join(block.text for block in result.content if block.type == "text")
        return {
            "type": "tool_result",
            "tool_use_id": call.id,
            "content": text or "(the tool returned nothing)",
            "is_error": bool(result.is_error),
        }
