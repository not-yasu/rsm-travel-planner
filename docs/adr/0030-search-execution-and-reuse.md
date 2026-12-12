# ADR-0030: Search runs in the request, per trip, with shared calls

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0013 stores each search as a snapshot, reuses an identical query for 60 seconds, shares one provider call between identical concurrent searches and names four outcomes. ADR-0014 derives the query from the trip and ranks results by a simple, visible score. Neither says where the provider call runs, who owns a snapshot, how concurrent searches share a call, or where the party size comes from: the provider requires `travelers` in every search and the trip did not record it.

## Decision

- **The provider is called during the request.** `POST /api/trips/{id}/searches` calls `POST /offers/search` with the provider timeout and answers with the stored result. No transaction is open during the call (ADR-0029).
- **A snapshot belongs to a trip.** It stores the normalized query, the provider's offers as received, `partial`, the supplier warnings, the provider's `searchedAt` and when the answer arrived. `GET /api/searches/{id}` is authorized through the trip, and someone outside it cannot tell the search from one that does not exist.
- **Reuse is per trip and per query.** The same query (places compared without case) for the same trip within `SEARCH_TTL_SECONDS` (60) returns the stored answer with 200 and `reused: true`; a new answer is 201. Freshness is judged with the database clock.
- **A partial answer is never reused.** Asking again may reach the suppliers that failed. A failed search stores nothing.
- **Identical searches arriving together share one call, per API process.** The second request waits for the first one's call (a table of calls in flight, in memory). Each waiter's own access is checked when the result is read for them. If the call fails, every waiter gets the failure.
- **Outcomes.** `complete`, `partial` (failed suppliers named, also when nothing was found) and `empty` are 200 or 201 with an `outcome` field; a failed search is 503 `provider_unavailable` with `Retry-After`, the provider's own when it sent one. A query the provider rejects is 422 `search_rejected`.
- **Freshness is in every answer:** `searched_at`, `fetched_at`, `age_seconds`, `fresh_until`, and each offer's `valid_until` and `expired`. Every price is `price_status: "estimate"`.
- **Ranking is computed on read, not stored.** The snapshot is what the provider said; how each offer fits is derived from the trip as it is now. Offers the provider marks unavailable are counted and left out. The rest are ordered: not yet in the itinerary, within the remaining budget, free of schedule conflicts (the itinerary's own rule, Q-007), cheaper, then offer id. Each result lists its reasons.
- **The trip records its party size.** `travelers` (1 to 20, the provider's limits) is required when creating a trip and changed by the organizer under the trip's version. A search uses the trip's first destination, dates and party size unless it says otherwise.

## Alternatives considered

- **Running searches in the worker, with the client polling or subscribing.** The request returns at once and retries are possible, but it needs the queue, more states and more waiting for a call that normally takes milliseconds and is already bounded by a timeout.
- **Snapshots shared between trips.** Fewer provider calls under heavy traffic, but two tables and the risk that something of one trip (permissions, ranking) leaks into what another reads.
- **A PostgreSQL advisory lock to share calls across replicas.** One call for the whole cluster, but it holds a database connection for the duration of an HTTP call, which a slow provider would turn into an exhausted pool.
- **No sharing of concurrent calls.** Simplest, but a burst of the same search multiplies provider calls exactly when rate limits are most likely.
- **Reusing partial answers.** Fewer calls while a supplier is down, but a user who retries would be shown the same gap for a minute after the supplier recovered.
- **Storing the ranking with the snapshot.** One computation, but it would describe a budget and an itinerary that may have changed since.
- **Asking for the party size in every search.** No change to the trip, but repeated on every search, and the assistant would have to ask or guess.

## Consequences

- A search request lasts as long as the provider takes, at most the timeout.
- With several API replicas, simultaneous identical searches can cause one provider call per replica; afterwards all of them reuse the stored answer.
- Two readers of the same snapshot can see different orders if the itinerary changed in between; `as_of` says when each was ranked.
- Within the freshness window a price can be out of date; adding an offer reads its current terms from the provider (ADR-0029).
- Trips that existed before the migration get a party of one.
- Snapshots older than 24 hours are deleted when a new one is stored, so the table needs no separate job at this scale.
