# Architecture

A modular monolith in Python: one codebase and one image run as two processes, the **API** and the **worker**, over **PostgreSQL**. The provider is reached only through its public HTTP contract; here it is a mock in its own service. A React app is served by nginx, and the assistant reaches the application's data through a read-only MCP server inside the API. Every decision below links to its ADR, which records the alternatives in full ([index](adr/README.md)).

## Components

```mermaid
flowchart LR
    browser["Browser<br/>React app"]
    subgraph deployment
        web["web<br/>nginx: static files,<br/>/api proxy without buffering"]
        api["api<br/>FastAPI: REST, SSE,<br/>assistant, MCP at /mcp"]
        worker["worker<br/>bookings, documents"]
        db[("PostgreSQL<br/>data, job queue,<br/>change notices")]
        files[("document files")]
    end
    provider["Provider<br/>(mock, HTTP contract)"]
    claude["Claude API"]

    browser --> web --> api
    api -- "SQL; LISTEN trip_events" --> db
    worker -- "SQL: claims jobs" --> db
    api -- "search, quote" --> provider
    worker -- "book, reconcile" --> provider
    worker --> files
    api -- "downloads" --> files
    api -- "assistant loop" --> claude
```

| Part | Responsibility | ADR |
| --- | --- | --- |
| API | REST under `/api` with problem details, sessions, authorization, search, itinerary, budget, live update streams, the assistant and its MCP server | [0002](adr/0002-modular-monolith.md), [0003](adr/0003-fastapi.md), [0007](adr/0007-rest-api.md) |
| Worker | Runs jobs from the PostgreSQL queue: sends bookings and reconciles their outcomes, renders documents | [0006](adr/0006-postgres-job-queue.md), [0031](adr/0031-booking-flow-and-worker.md), [0033](adr/0033-document-generation.md) |
| PostgreSQL | All state: trips, items, bookings, searches, documents, sessions, jobs; triggers that announce changes | [0004](adr/0004-postgresql.md), [0035](adr/0035-live-update-delivery.md) |
| Provider mock | The supplied contract, unchanged, with durable bookings, idempotency and a control API for faults | [0011](adr/0011-provider-mock.md) |
| Web | Static React build; `/api` proxied on the same origin for the session cookie and streaming | [0023](adr/0023-frontend.md), [0036](adr/0036-frontend-implementation.md) |

Inside the backend, modules depend only on the ones below them, enforced by import-linter in CI:

```text
assistant · documents · live        read and present
bookings · search                   work with the provider
trips                               trips, participants, itinerary
access · provider · jobs            identity and policy, provider client, queue
```

## Main flows

- **Search** (US-03, [ADR-0030](adr/0030-search-execution-and-reuse.md)). The API asks every supplier in parallel within the provider timeout, stores the answer as a snapshot and ranks it against the itinerary and the remaining budget. A failed supplier makes the answer partial and named, never a silent empty list. Identical searches within 60 seconds reuse the snapshot, labelled with its age; simultaneous identical searches share one provider call.
- **Itinerary edits** (US-04, US-06, [ADR-0009](adr/0009-optimistic-concurrency.md)). Every trip and item has a version. A change carries the version it was based on (`If-Match`); a stale one is refused with 412 and the current state, so nothing is overwritten silently. Adding an offer reads its current terms from the provider.
- **Booking** (US-07, US-08, [ADR-0010](adr/0010-booking-intents.md), [ADR-0031](adr/0031-booking-flow-and-worker.md)). A request must carry the terms the user reviewed; if the provider's terms differ, nothing is requested and the new ones are returned for review. Otherwise the API records a booking intent with its idempotency key and client reference, and answers `requested`. The worker sends it. A lost response or an outage makes it `unknown`, never failed or confirmed, and the worker reconciles it: a lookup by reference, then a replay under the same key, with backoff.
- **Live updates** ([ADR-0008](adr/0008-sse-live-updates.md), [ADR-0035](adr/0035-live-update-delivery.md)). Database triggers send a notice for every committed change to a trip's records; each API process listens and forwards it to that trip's server-sent event streams, after checking the viewer's access again. Notices only name what changed; the client refetches through the API.
- **Documents** (US-09, US-10, [ADR-0015](adr/0015-trip-documents.md), [ADR-0033](adr/0033-document-generation.md)). A request freezes a snapshot of the trip at once; the worker renders the PDF from it deterministically and records its SHA-256. Downloads are checked against the checksum, and a lost or damaged file is rendered again from the snapshot.
- **Assistant** (US-11, US-12, [ADR-0019](adr/0019-assistant-loop.md), [ADR-0034](adr/0034-assistant-implementation.md)). The API runs the model loop and acts as an MCP client of its own `/mcp` server, with a short-lived token naming the user. The six tools are reads, call the same use cases as the REST API with the same permission checks, and read through connections where PostgreSQL rejects writes. Answers stream to the browser; an incomplete answer is reported as an error, not as an answer.

## Key decisions

| Decision | Instead of | Why | ADR |
| --- | --- | --- | --- |
| Modular monolith, API and worker processes | Microservices | One deployment and one database transaction per use case; the worker isolates slow provider calls from requests | [0002](adr/0002-modular-monolith.md) |
| Job queue in PostgreSQL (`SKIP LOCKED`, leases) | Redis or a broker | A job is enqueued in the same transaction as the data it acts on; no second system to run | [0006](adr/0006-postgres-job-queue.md) |
| Booking intents executed by the worker | Calling the provider in the request | A crash or timeout leaves a persisted intent that is resumed, with the same idempotency key | [0010](adr/0010-booking-intents.md) |
| Optimistic concurrency with versions | Locks or last write wins | No lost updates and no locks held across user think time | [0009](adr/0009-optimistic-concurrency.md) |
| Server-sent events that name changes, then refetch | WebSockets carrying data | One-way is enough; permissions are applied once, by the API that serves the data | [0008](adr/0008-sse-live-updates.md) |
| Decimal strings and `Decimal`, one rounding rule | Floats or integer cents in the API | Exact sums; derived values round once, half up, in one place | [0012](adr/0012-money-and-rounding.md) |
| Central authorization policy | Checks spread through handlers | One permission matrix, tested request by request for every role | [0017](adr/0017-authorization.md) |
| Read-only MCP server inside the API, used by the backend's own loop | A separate MCP service or tools with write access | Shares authentication and use cases; the read-only rule is enforced in three layers | [0018](adr/0018-read-only-mcp-server.md), [0034](adr/0034-assistant-implementation.md) |
| Tests against real PostgreSQL and a running provider mock with injected faults | Mocks of the database and HTTP client | The failures that matter (timeouts, lost responses, races, restarts) only happen with real infrastructure | [0022](adr/0022-testing-strategy.md) |

## Guarantees

Each guarantee is checked by the tests named; [demo.md](demo.md) shows the visible ones by hand.

| Guarantee | How | Tests |
| --- | --- | --- |
| An unknown or pending outcome is never shown as booked or failed | Booking states keep `unknown` and `pending` apart from `confirmed`, `failed` and `rejected`; the UI and the assistant use the same explanations | `test_a_lost_response_is_unknown_not_failed_and_is_reconciled_without_a_second_booking`, `test_an_outage_leaves_the_booking_unknown_until_the_provider_answers` |
| One booking per intent at the provider, whatever fails or repeats | One idempotency key and client reference stored with the intent; lookup before replay; row locks for simultaneous requests and workers | `test_simultaneous_requests_for_one_item_create_one_booking`, `test_workers_handling_the_same_booking_at_once_book_it_once`, `test_a_worker_killed_mid_booking_is_resumed_by_another_without_a_duplicate` |
| Nothing is booked at terms the user did not review | The request carries the reviewed revision and price; the API and then the worker compare them with the provider's | `test_terms_that_changed_since_the_user_saw_them_must_be_reviewed_first`, `test_a_price_that_changes_before_the_provider_accepts_needs_a_new_confirmation` |
| No change is lost to a concurrent one | Versions and `If-Match`; of simultaneous changes to one version exactly one is saved | `test_of_many_simultaneous_changes_to_one_version_exactly_one_is_saved`, stale moves and removals in `test_itinerary.py` |
| A trip id grants nothing | Every request, stream and tool goes through the policy; non-participants get the same 404 as for a missing trip | `test_each_request_is_allowed_only_to_the_roles_in_the_matrix`, `test_a_nonparticipant_cannot_tell_a_trip_from_one_that_does_not_exist`, the per-tool permission tests in `test_assistant.py` |
| The assistant cannot change anything | Read tools only, read-only connections enforced by PostgreSQL, the REST use cases' permission checks | Tool list and read-only tests in `test_assistant.py`; model-backed evaluation grades that no answer claims an action |
| Money is exact and reproducible | `Decimal` everywhere, decimal strings on the wire, one rounding function; shares add up to the total | `test_money.py`, `test_the_budget_tells_confirmed_in_progress_and_estimated_amounts_apart` |
| A confirmed price stays what was confirmed | The accepted terms are stored with the booking and become the item's terms | `test_a_confirmed_price_does_not_follow_later_provider_prices`, `test_a_confirmed_amount_stays_when_provider_prices_change` |
| A document shows the trip as it was when requested, and its bytes are verified | Frozen snapshot, deterministic rendering, SHA-256 on every download, regeneration on mismatch | `test_documents.py` |
| Partial provider answers stay useful and are labelled | Per-supplier outcomes; partial answers name the failed suppliers and are not reused | `test_when_one_supplier_fails_the_others_results_stay_useful`, `test_a_partial_answer_is_not_reused_so_a_retry_can_be_complete` |
| A client that refetches on `ready` and `resync` converges to the committed state | Subscribe before `ready`; a lost listener or a slow client gets `resync` | `test_a_lost_listening_connection_makes_streams_resync_and_recovers`, `test_a_client_that_falls_behind_gets_one_resync_instead_of_a_backlog` |

## Known limitations

- **Identity.** Test users with a passwordless development login; sharing adds an existing user by email, without invitations ([ADR-0016](adr/0016-test-identities-and-sessions.md), Q-016). Production would put an OIDC provider in front of the same sessions and policy.
- **No cancellation.** A confirmed booking stays in the plan, and its item cannot be removed (Q-024).
- **Long outages need a person.** After the provider's seven-day idempotency retention a booking still unresolved is only looked up by reference and, if that settles nothing, flagged for review (Q-025).
- **The budget counts bookings in progress** until their outcome is known, so a booking that later fails is counted meanwhile (Q-026).
- **Search freshness.** Results can be up to 60 seconds old (always labelled); booking re-checks the current terms. With several API replicas, simultaneous identical searches can cause one provider call per replica.
- **Schedule rules are simple.** Overlapping times only; travel time between places is not considered (Q-007, Q-017).
- **Live updates are hints.** Events name what changed and the client refetches; `NOTIFY` throughput and one connection per open tab bound the scale before a dedicated pub/sub would be needed ([ADR-0008](adr/0008-sse-live-updates.md)).
- **Assistant conversations live in the browser** and are lost on reload; only the built-in assistant can use the MCP server (Q-031, Q-033).
- **No tracing yet.** Logs carry request and user ids, and each booking keeps its history of state changes; the OpenTelemetry traces and the request ids stored on bookings and documents planned in [ADR-0026](adr/0026-observability.md) are not implemented.
- **Documents are stored on a local volume** here; production would use object storage with signed URLs ([ADR-0015](adr/0015-trip-documents.md)).
- **The provider mock** serializes writes with SQLite, simulates a lost response by holding it after the commit rather than resetting the connection, and shares its clock and faults among all callers ([provider-mock/README.md](../provider-mock/README.md#limitations)).
- **Frontend tests** run against a fake API in jsdom; layout and real browsers are not tested, and the full stack is checked by the Compose smoke job ([ADR-0036](adr/0036-frontend-implementation.md)).

Every other assumption made where the requirements left room is in [assumptions.md](assumptions.md).
