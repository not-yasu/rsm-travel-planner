# ADR-0013: Search snapshots and freshness

- Status: Accepted
- Date: 2026-12-10

## Context

US-03 requires searching through the provider contract; showing price, currency, schedule, availability and restrictions; distinguishing complete, partial, empty and failed searches; keeping successful results useful when a supplier fails; never presenting estimates as confirmed; and making freshness clear. The provider may rate-limit (429) or be unavailable (503), and search does not hold inventory or guarantee price.

## Decision

- Each search is stored as a snapshot: normalized query, offers, the provider's `searchedAt`, `partial` and per-supplier `warnings`.
- An identical query within a short TTL (60 seconds, configurable) reuses the snapshot instead of calling the provider. Identical concurrent searches share one provider call.
- Results always show their age, an "estimate" label and each offer's `validUntil`.
- Four explicit outcomes: complete; partial (with the failed suppliers named); empty (`partial = false`, no offers); failed (with a retry hint, honouring `Retry-After`).
- Provider calls have timeouts, so the interface never waits indefinitely.
- Adding an offer to the itinerary or booking it refreshes its terms with `GET /offers/{id}`. Itinerary items keep the revision and `validUntil`, so expired prices are flagged (US-04).
- Snapshots older than 24 hours are purged.

## Alternatives considered

- **No reuse.** Always fresh, but every reload calls the provider, increasing rate-limit errors, and the user and the assistant can see different results for the same query.
- **Redis or in-process cache.** Fast, but adds a component (Redis) or diverges between replicas (in-process), and keeps no record of what a user or the assistant saw.

## Consequences

- The assistant cites snapshot and offer ids that exist, which makes its recommendations checkable (ADR-0021).
- The snapshot table grows with traffic; if volume requires it, it is partitioned by day and old partitions are dropped.
- The TTL trades freshness against provider load and is tuned with the observed rate of `OFFER_CHANGED` responses.
