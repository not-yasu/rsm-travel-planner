"""Change notices from PostgreSQL, fanned out to this process's open streams (ADR-0035).

One connection per API process listens on ``trip_events``; the triggers of migration 0008
send there. A notice is a hint to refetch, never state: whenever notices may have been
lost (the listening connection dropped, a client fell behind), the streams concerned get
``resync`` and refetch everything they show.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

import asyncpg
import structlog
from sqlalchemy import make_url

CHANNEL = "trip_events"
# How the listening connection shows in pg_stat_activity.
APPLICATION_NAME = "travel-planner-live"

log = structlog.get_logger()


@dataclass(frozen=True)
class Notice:
    type: str
    data: dict[str, Any] = field(default_factory=dict)


# Notices may have been lost: refetch everything.
RESYNC = Notice("resync")
# The process is shutting down: end the stream, the client reconnects elsewhere.
CLOSE = Notice("close")


class Subscription:
    """One stream's notices, in order, with a bounded backlog."""

    def __init__(self, size: int) -> None:
        self._queue: asyncio.Queue[Notice] = asyncio.Queue(size)

    def push(self, notice: Notice) -> None:
        try:
            self._queue.put_nowait(notice)
        except asyncio.QueueFull:
            # The client is not reading fast enough. Which notices it missed no longer
            # matters: it refetches everything, and the backlog is dropped.
            while not self._queue.empty():
                self._queue.get_nowait()
            self._queue.put_nowait(CLOSE if notice is CLOSE else RESYNC)

    async def next(self, seconds: float) -> Notice | None:
        """The next notice, or None if none arrives within ``seconds``."""
        try:
            async with asyncio.timeout(seconds):
                return await self._queue.get()
        except TimeoutError:
            return None


class Hub:
    def __init__(
        self,
        database_url: str,
        *,
        queue_size: int = 100,
        ping_seconds: float = 15,
        retry_max_seconds: float = 30,
    ) -> None:
        self._dsn = make_url(database_url).set(drivername="postgresql").render_as_string(False)
        self._queue_size = queue_size
        self._ping_seconds = ping_seconds
        self._retry_max_seconds = retry_max_seconds
        self._subscriptions: defaultdict[uuid.UUID, set[Subscription]] = defaultdict(set)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.listening = asyncio.Event()
        self._listened = False
        self.closing = False

    @contextmanager
    def subscribe(self, trip_id: uuid.UUID) -> Iterator[Subscription]:
        subscription = Subscription(self._queue_size)
        if self.closing:
            subscription.push(CLOSE)
        self._subscriptions[trip_id].add(subscription)
        try:
            yield subscription
        finally:
            subscribers = self._subscriptions[trip_id]
            subscribers.discard(subscription)
            if not subscribers:
                del self._subscriptions[trip_id]

    def close(self) -> None:
        """End every open stream, so a shutdown does not wait for clients to leave."""
        self.closing = True
        self._broadcast(CLOSE)

    def close_threadsafe(self) -> None:
        """``close`` from a signal handler or another thread."""
        if self._loop is not None:
            # A loop that has already stopped has no streams left to end.
            with suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self.close)

    def _broadcast(self, notice: Notice) -> None:
        for subscriptions in self._subscriptions.values():
            for subscription in subscriptions:
                subscription.push(notice)

    def _deliver(self, _connection: object, _pid: int, _channel: str, payload: object) -> None:
        try:
            data = json.loads(str(payload))
            trip_id = uuid.UUID(data.pop("trip"))
            notice = Notice(data.pop("type"), data)
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("live.bad_notice", payload=str(payload)[:200])
            return
        for subscription in self._subscriptions.get(trip_id, ()):
            subscription.push(notice)

    async def run(self) -> None:
        """Listen until cancelled, reconnecting with growing waits after a failure."""
        self._loop = asyncio.get_running_loop()
        delay = 1.0
        while True:
            self._listened = False
            try:
                await self._listen()
            except asyncio.CancelledError:
                raise
            except Exception as error:  # the listener outlives any failure
                if self._listened:
                    # It worked until now: try again soon, then back off.
                    delay = 1.0
                log.warning("live.listener_lost", error=repr(error), retry_in_seconds=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._retry_max_seconds)

    async def _listen(self) -> None:
        connection = await asyncpg.connect(
            self._dsn,
            timeout=self._ping_seconds,
            server_settings={"application_name": APPLICATION_NAME},
        )
        lost = asyncio.Event()
        connection.add_termination_listener(lambda _: lost.set())
        try:
            await connection.add_listener(CHANNEL, self._deliver)
            self.listening.set()
            self._listened = True
            log.info("live.listening")
            # Streams opened while nobody listened may have missed notices.
            self._broadcast(RESYNC)
            while True:
                with suppress(TimeoutError):
                    async with asyncio.timeout(self._ping_seconds):
                        await lost.wait()
                if lost.is_set():
                    raise ConnectionError("the listening connection was closed")
                # A connection silently cut (no FIN) is found by using it.
                async with asyncio.timeout(self._ping_seconds):
                    await connection.fetchval("SELECT 1")
        finally:
            self.listening.clear()
            connection.terminate()
