# ADR-0035: Live update notices from triggers, rechecked streams and resync

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0008 decided Server-Sent Events per trip, fed by PostgreSQL `NOTIFY` and `LISTEN`, carrying hints to refetch rather than state. Building it left open who sends the notices, what happens to a stream whose user loses access while it is open, what a process does when its listening connection drops or a client reads too slowly, and how a stream that never ends lets the server shut down. US-02 requires permissions on status subscriptions; the cross-cutting requirements ask that the client recover its view without depending on every notification arriving.

## Decision

**Notices come from triggers.** Migration 0008 adds an `AFTER INSERT OR UPDATE OR DELETE ... FOR EACH ROW` trigger to `trips`, `itinerary_items`, `trip_members`, `bookings` and `documents`. It calls `pg_notify('trip_events', ...)` with the trip id, the event (`trip.changed`, `item.changed`, `member.changed`, `booking.changed`, `document.changed`), the record's id (a membership's user), its version when it has one, and `deleted` for deletions. Never the record's data. `pg_notify` runs in the writing transaction, so a rolled-back change sends nothing, and every writer sends it: the API, the worker, document repair or a manual fix.

**One listener per API process.** A connection named `travel-planner-live` listens on `trip_events` and hands each notice to the open streams of that trip. It is checked every heartbeat (`SELECT 1`, so a connection cut silently is found), and on failure it reconnects with growing waits (1 to 30 seconds). Whenever it starts listening, every open stream gets `resync`: notices sent while nobody listened are lost.

**The stream.** `GET /api/trips/{id}/events` requires the subscribe permission (any participant; 404 otherwise). It subscribes before sending `ready`, so nothing committed after the client's refetch is missed, and sets `retry: 3000`. Then it forwards notices and sends a comment every heartbeat (`LIVE_HEARTBEAT_SECONDS`, 15 by default). There is no replay and no `Last-Event-ID`: on `ready` and `resync` the client refetches everything it shows, on any other event what it names.

**Access is checked again on every notice and every heartbeat.** The session must still be valid and its user still a participant. Otherwise the stream sends `access_lost` and ends, and the reconnection gets 401 or 404. Removing a participant cuts their stream at once, because the removal itself is a notice. A sign-out or expiry cuts it within one heartbeat.

**Slow clients.** Each stream has a backlog of 100 notices. A client that falls further behind loses the backlog and gets one `resync` instead.

**Shutdown.** The API runs uvicorn through a subclass whose exit handler first ends every stream. Otherwise uvicorn would wait for streams that never end until its graceful timeout.

## Alternatives considered

- **Explicit `notify` calls in each use case.** Visible in Python, but there are a dozen write paths across four modules and the worker; one that forgets leaves clients stale until they reconnect.
- **SQLAlchemy `after_flush` hooks.** Automatic in Python, but blind to Core `UPDATE` statements, which the code uses for optimistic concurrency and worker transitions.
- **An events table with replay from `Last-Event-ID`.** Fewer refetches, but it needs retention and still has to fall back to a refetch once events are purged. The refetch is needed anyway, so the table adds no guarantee.
- **Checking access only when membership changes.** No periodic query, but a membership notice lost during a listener outage would leave the stream open.
- **Closing streams on listener loss or overflow.** Simpler, but every client of a process would reconnect at once.

## Consequences

- Every write sends a notice, including worker bookkeeping that changes nothing visible. They are small, and PostgreSQL folds identical notices within one transaction.
- Each stream costs one API connection plus two small queries per notice and per heartbeat. `NOTIFY` throughput limits apply as in ADR-0008.
- Clients must treat events as hints: the guarantee is that a client which refetches on `ready` and `resync` converges to the committed state, not that every change is announced.
- Tests read streams from a real uvicorn server, with changes made by other API instances and the worker, and the listening connection terminated in PostgreSQL.
