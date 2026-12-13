# ADR-0008: Live updates with Server-Sent Events and refetch

- Status: Accepted; event names, notice delivery and access checks are refined by [ADR-0035](0035-live-update-delivery.md)
- Date: 2026-12-10

## Context

Participants need to see booking outcomes, document generation progress and changes made by others. The PRD requires that the application "can recover its view of state after disconnections without depending on every notification arriving", and that permissions apply to status subscriptions too (US-02).

## Decision

- `GET /api/trips/{id}/events` streams Server-Sent Events for one trip.
- Events carry only a type, identifiers and versions (`item.changed`, `booking.updated`, `document.updated`). They are hints to refresh, never the source of truth.
- On connect and every reconnect, the client refetches the state it displays; on each event it invalidates the affected queries (ADR-0023).
- Writers issue `NOTIFY` inside the writing transaction, so PostgreSQL delivers it only after commit. Each API replica `LISTEN`s and forwards events to its open streams.
- A heartbeat comment is sent about every 15 seconds so proxies and load balancers keep the connection open.
- Authorization is checked when subscribing (ADR-0017). A stream is closed when its user loses access to the trip. Because events contain no trip data, a late event cannot leak information: the refetch goes through authorized endpoints.

## Alternatives considered

- **WebSocket.** Bidirectional, which is not needed: user actions go through REST. Reconnection, heartbeats and resynchronisation would have to be built by hand.
- **Polling only.** Simple and robust, but latency equals the interval and the load is constant even when nothing changes. Refetching on window focus and network reconnect remains as a fallback.

## Consequences

- `EventSource` cannot send custom headers, so authentication uses a session cookie (ADR-0016).
- Each open tab holds one connection; HTTP/2 at the edge avoids browser per-host connection limits.
- `NOTIFY` payloads are limited to 8000 bytes and share one channel's throughput; at much higher event rates, fan-out moves to a dedicated pub/sub (for example Redis or NATS).
- A user learns whether their own change was saved from the response to their request, not from an event.
