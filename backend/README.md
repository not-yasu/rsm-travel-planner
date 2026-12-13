# Backend

The travel planner API: FastAPI on PostgreSQL through async SQLAlchemy, with Alembic migrations ([ADR-0002](../docs/adr/0002-modular-monolith.md), [ADR-0003](../docs/adr/0003-fastapi.md), [ADR-0005](../docs/adr/0005-sqlalchemy-and-alembic.md)). One image runs every backend process; the worker joins it with the job queue ([ADR-0006](../docs/adr/0006-postgres-job-queue.md)).

## Running it

The whole environment runs with `docker compose up --build` from the repository root. For development, run PostgreSQL and the provider mock in Compose and the API natively with reload:

```bash
cp ../.env.example ../.env                         # once
docker compose up --detach postgres provider-mock  # from the repository root
uv sync
uv run --env-file ../.env travel-planner-migrate
uv run --env-file ../.env travel-planner-seed
uv run --env-file ../.env uvicorn --factory travel_planner.app:create_app_from_env --reload
```

| Command | Purpose |
| --- | --- |
| `travel-planner-api` | API server (the image's default command). |
| `travel-planner-migrate` | Applies pending migrations and exits. |
| `travel-planner-worker` | Runs background jobs: sends booking requests to the provider and follows them to an outcome. Any number can run; stopping or killing one loses nothing. |
| `travel-planner-seed` | Creates or updates the test users and exits. Refuses to run unless `AUTH_DEV_LOGIN` is enabled. |

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | required | `postgresql+asyncpg://user:password@host:5432/database` (percent-encode reserved characters in the password). |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `LOG_FORMAT` | `json` | `json` (one object per line) or `console` (readable, for development). |
| `API_HOST`, `API_PORT` | `127.0.0.1`, `8000` | Listening address (the image uses `0.0.0.0`). |
| `AUTH_DEV_LOGIN` | `false` | Enables the passwordless development login and `travel-planner-seed`. |
| `SESSION_TTL_HOURS` | `168` | Hours a session lasts after signing in. |
| `PROVIDER_BASE_URL` | `http://127.0.0.1:4010/v1` | Base URL of the travel provider's contract. |
| `PROVIDER_TOKEN` | required by the API | Bearer token for the provider. The migration and seed commands do not need it. |
| `PROVIDER_TIMEOUT_SECONDS` | `5` | How long a provider call may take before it is reported as unavailable. |
| `SEARCH_TTL_SECONDS` | `60` | How long a stored search answers the same query for the same trip. |
| `BOOKING_RETRY_BASE_SECONDS` | `5` | First wait before a booking without a known outcome is checked again; it doubles each time. |
| `BOOKING_RETRY_MAX_SECONDS` | `300` | The longest wait between those checks. |
| `BOOKING_RECONCILE_DAYS` | `7` | How long the creating request may be repeated: the provider's retention of idempotency keys. |
| `WORKER_POLL_SECONDS` | `1` | How often an idle worker looks for due jobs. |
| `DOCUMENTS_DIR` | `var/documents` | Where trip documents are stored. The API and the worker must share it. |
| `DOCUMENT_MAX_TRIES` | `5` | Attempts to store a document's file before the document is reported as failed. |
| `SESSION_COOKIE_SECURE` | `true` | Sends the session cookie over HTTPS only; `false` only for local development over HTTP. |

## Operational behavior

- **Health.** `GET /healthz` answers while the process is alive and never touches the database. `GET /readyz` is 200 only when the database answers within 3 seconds and its schema is at a revision this code knows; otherwise it is 503 with the failing check ([ADR-0025](../docs/adr/0025-deployment.md)). A schema already migrated by a newer release counts as ready, because migrations follow expand/contract: the previous release keeps serving during a rolling deploy.
- **Migrations** never run on API startup. `travel-planner-migrate` runs them as a separate step (the `migrate` service in Compose, a release job in production) and takes a PostgreSQL advisory lock, so concurrent migrators apply each revision once.
- **Errors** are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details (`application/problem+json`) with `type`, `title`, `status`, `detail`, `instance` and `request_id`, plus a stable `code` where a client needs to tell errors apart; validation errors add an `errors` list. Unexpected errors are logged with their traceback and returned as a generic 500 ([ADR-0007](../docs/adr/0007-rest-api.md)).
- **Logs** are JSON lines from structlog, including those of uvicorn and SQLAlchemy. Every line written while handling a request carries its `request_id`, which is also returned in the `X-Request-Id` header, and the `user_id` once the session is resolved. A caller's own `X-Request-Id` is kept when it is 1 to 64 characters of `A-Z a-z 0-9 . _ -` ([ADR-0026](../docs/adr/0026-observability.md)).

## Signing in

There is no identity system: the application has four test users and a development login ([ADR-0016](../docs/adr/0016-test-identities-and-sessions.md), [ADR-0027](../docs/adr/0027-session-storage-and-test-users.md)). Trip roles are granted per trip, so no test user is an organizer, editor or viewer by itself.

| Request | Result |
| --- | --- |
| `GET /api/auth/dev-users` | The test users: `alice`, `bruno`, `carla` and `diego` `@example.test`. |
| `POST /api/auth/dev-login` with `{"email": "alice@example.test"}` | Starts a session and sets the `tp_session` cookie. 401 for an unknown email. |
| `GET /api/me` | The signed-in user, or 401 (`not_authenticated`). |
| `POST /api/auth/logout` | Ends the session and clears the cookie. |

```bash
curl --cookie-jar cookies.txt --header 'Content-Type: application/json' --header 'X-Requested-With: curl' \
  --data '{"email": "alice@example.test"}' http://127.0.0.1:8000/api/auth/dev-login
curl --cookie cookies.txt http://127.0.0.1:8000/api/me
```

- **Sessions** live in PostgreSQL, so they survive an API restart and can be revoked at once. The cookie is `HttpOnly` and `SameSite=Lax` and holds a random 256-bit token; the database stores only its SHA-256. A session lasts `SESSION_TTL_HOURS` from sign-in, judged by the database clock.
- **CSRF.** Every `POST`, `PUT`, `PATCH` and `DELETE` under `/api` must send the `X-Requested-With` header (any value), or it is rejected with 403 (`csrf_header_required`).
- **Disabled by default.** Without `AUTH_DEV_LOGIN=true` the two `dev-` endpoints answer 404 and the seed command refuses to run.

## Trips and sharing

| Request | Who | Result |
| --- | --- | --- |
| `POST /api/trips` | Anyone signed in | Creates a trip; its creator is its organizer. 201 with `Location` and `ETag`. |
| `GET /api/trips` | Anyone signed in | The trips you participate in, with your `role` on each. |
| `GET /api/trips/{id}` | Participants | The trip and its `ETag`. |
| `PATCH /api/trips/{id}` | Organizer | Changes only the fields sent. Requires `If-Match`. |
| `GET /api/trips/{id}/members` | Participants | Everyone with access and their role. |
| `POST /api/trips/{id}/members` | Organizer | `{"email", "role"}` with `viewer` or `editor`: grants access or changes it. |
| `DELETE /api/trips/{id}/members/{user_id}` | Organizer | Removes access, effective on that person's next request. |

A trip has a name, one or more destinations in order, a start and an end date, a party size and a budget ([ADR-0028](../docs/adr/0028-trip-record-and-membership.md)):

```json
{
  "name": "Portugal in spring",
  "destinations": ["Lisbon", "Porto"],
  "start_date": "2027-04-10",
  "end_date": "2027-04-17",
  "travelers": 2,
  "budget": {"amount": "2500.00", "currency": "USD"}
}
```

- **Money** is USD only and travels as a string with exactly two decimals, the provider's `Money` shape. A JSON number is rejected, because a float cannot hold most cent values exactly ([ADR-0012](../docs/adr/0012-money-and-rounding.md), [money.py](src/travel_planner/money.py)).
- **Permissions** come from one function, `access.authorize(session, user, trip_id, action)`, called inside the transaction of every use case ([ADR-0017](../docs/adr/0017-authorization.md), [policy.py](src/travel_planner/access/policy.py)). Someone who is not a participant gets the same 404 (`trip_not_found`) as for a trip that does not exist. A participant whose role is not enough gets 403 (`role_not_allowed`) naming their role and the one required.
- **Concurrent changes** ([ADR-0009](../docs/adr/0009-optimistic-concurrency.md)). Every trip has a `version`, returned as the `ETag` (`"3"`). `PATCH` must send it back in `If-Match`:
  - without `If-Match`: 428 (`precondition_required`), so no client overwrites blindly;
  - with a version that is no longer current: 412 (`version_conflict`), with the trip as it is now in `current`, who changed it, and its `ETag`. Nothing of the refused change is saved;
  - the comparison and the write are one `UPDATE ... WHERE version = :expected`, so of several simultaneous changes to the same version exactly one is saved.
- **The organizer** is the creator and cannot be changed or removed (409 `organizer_is_fixed`); the database also allows only one organizer row per trip.
- **Module boundaries** ([ADR-0002](../docs/adr/0002-modular-monolith.md)). `trips` uses `access` only through what `travel_planner.access` exports, and `access` never imports `trips`; `search` and `bookings` sit above `trips` in the same way, and `jobs` below everything. `uv run lint-imports` checks it.

## Itinerary

An item is a provider offer the group selected, with a copy of the terms the provider quoted ([ADR-0029](../docs/adr/0029-itinerary-items.md)).

| Request | Who | Result |
| --- | --- | --- |
| `GET /api/trips/{id}/itinerary` | Participants | Items in order, warnings, cost totals, the rules applied and the instant they were evaluated (`as_of`). |
| `POST /api/trips/{id}/items` | Editors | `{"offer_id"}`: reads the provider's current terms and adds the offer last. 201, or 200 with the existing item if the offer was already there. |
| `PATCH /api/trips/{id}/items/{item}` | Editors | `{"after": "<item id>" \| null}`: moves the item after another one, or first. Requires `If-Match`. |
| `DELETE /api/trips/{id}/items/{item}` | Editors | Removes the item. Requires `If-Match`. |
| `POST /api/trips/{id}/items/{item}/quote` | Editors | Replaces the item's terms with the provider's current ones and lists which changed. |

- **Estimates.** Every price is `price_status: "estimate"`: what the provider quoted at `quoted_at`, valid until `valid_until`. It changes only when someone refreshes it. Totals are exact sums ([ADR-0012](../docs/adr/0012-money-and-rounding.md)).
- **Adding is idempotent.** An offer is in a trip at most once, so a double click or two editors adding the same offer produce one item. Additions never conflict with each other.
- **Changes are per item.** Each item has its own `version` and `ETag`. Moving one writes only that row (it takes a position between its new neighbours), so editors working on different items never conflict. A stale move or removal gets 412 with the current item; one without `If-Match` gets 428; an item someone else removed gets 404 (`item_not_found`).
- **Provider failures.** The provider is called with a timeout and never inside a database transaction. If it is unreachable, slow, rate-limited or answers nonsense, the request fails with 503 (`provider_unavailable`), a `Retry-After` header and the reason, and nothing is saved. Reading, moving and removing do not need the provider.
- **Warnings** are computed on every read, never stored:

| Code | Meaning |
| --- | --- |
| `price_expired` | The quote's validity has passed; refresh it. |
| `offer_unavailable` | The provider no longer offers it. |
| `schedule_overlap` | Transport and activities overlap each other, or two accommodations do. |
| `outside_trip_dates` | The item's dates fall outside the trip's. |
| `night_without_accommodation` | A night of the trip has no accommodation. |
| `no_transport` | The itinerary has no transport. |
| `over_budget` | The estimated total exceeds the budget. |

  The scheduling rules are simplified, and the response states them in `rules`: travel time between places is ignored, an accommodation does not conflict with what happens during the stay, and days are the local dates the provider gives.

## Search

A search asks the provider for the options of one category and stores the answer ([ADR-0013](../docs/adr/0013-search-snapshots.md), [ADR-0030](../docs/adr/0030-search-execution-and-reuse.md)).

| Request | Who | Result |
| --- | --- | --- |
| `POST /api/trips/{id}/searches` | Participants | `{"category"}` plus optional `destination`, `origin` (required for transport), `starts_on`, `ends_on`, `travelers`; what is omitted comes from the trip. 201 with a new answer, 200 when a stored one is reused. |
| `GET /api/searches/{search}` | Participants of its trip | The stored answer, ranked against the trip as it is now. |

- **Four outcomes.** `outcome` is `complete`, `partial` (the suppliers that failed are in `suppliers_failed`; the others' results are listed) or `empty`. A failed search, where no supplier answered, is 503 (`provider_unavailable`) with `Retry-After`, and nothing is stored.
- **Freshness.** Every answer says when the provider searched (`searched_at`), when it arrived (`fetched_at`), how old it is (`age_seconds`) and until when the same query reuses it (`fresh_until`). Each result has its `valid_until` and whether it has `expired`. Prices are `price_status: "estimate"`: a search holds nothing and guarantees no price.
- **Reuse.** The same query for the same trip within `SEARCH_TTL_SECONDS` gets the stored answer without calling the provider. Partial answers are not reused. Identical searches arriving together at one API process share a single provider call.
- **Ranking** ([ADR-0014](../docs/adr/0014-search-relevance.md), [ranking.py](src/travel_planner/search/ranking.py)). Unavailable offers are left out and counted. The rest are ordered: not yet in the itinerary, within the remaining budget, without a schedule conflict, cheaper. Each result lists its `reasons`, and the order is recomputed on every read from the current itinerary and budget.
- Answers are kept for 24 hours.

## Bookings

A booking is one attempt to book an itinerary item at terms the user accepted ([ADR-0010](../docs/adr/0010-booking-intents.md), [ADR-0031](../docs/adr/0031-booking-flow-and-worker.md)). The API records the request; the worker (`travel-planner-worker`) talks to the provider.

| Request | Who | Result |
| --- | --- | --- |
| `POST /api/trips/{id}/items/{item}/bookings` | Editors | `{"revision", "price"}`: the terms on screen. 202 with the booking as `requested`; 200 with the existing booking if the item already has one in progress or confirmed. |
| `GET /api/trips/{id}/bookings` | Participants | Every attempt with its own outcome, explanation and next steps. |
| `GET /api/trips/{id}/bookings/{booking}` | Participants | One booking with its history. |
| `POST /api/trips/{id}/bookings/{booking}/check` | Editors | Has an unresolved booking checked now instead of at its next retry. |

- **Current terms first.** The request reads the provider's current terms. If the option is unavailable (409 `offer_unavailable`) or its revision or price are not the ones sent (409 `terms_changed`, with the current ones), nothing is requested. The provider checks them again, atomically, when the worker sends the booking.
- **Statuses.** In progress: `requested`, `submitting`, `pending` (the provider accepted it and has not decided), `unknown` (a request was sent and no answer arrived: it may or may not be booked). Final: `confirmed`, `failed` (the provider accepted and then could not complete it), `rejected` (no longer available), `needs_confirmation` (the terms changed before the provider accepted). Only `confirmed` has `booked: true` and `price_status: "confirmed"`.
- **Unknown is never guessed.** It becomes `confirmed` or `failed` only when a provider response says so. The worker looks the booking up by its reference and repeats the same request with the same idempotency key, with growing waits, for seven days. After that the request is never sent again; if a lookup settles nothing the booking keeps its status and is flagged `needs_review`.
- **No duplicates.** The reference (`trip-{trip}-item-{item}-attempt-{n}`) and the idempotency key are stored with the request before anything is sent, so every retry and every worker sends the same ones. One item has at most one booking in progress or confirmed.
- **Each booking has its own outcome.** One failing changes nothing about another that was confirmed. A new attempt after a failure is a new booking with a new reference and key, requested by a person.
- **Held items.** An item with a booking in progress or confirmed is `held`: removing or re-quoting it is 409 (`item_booked`). A booking that booked nothing releases it.
- **History.** Every change of status is appended with its cause and never rewritten.

## Budget

`GET /api/trips/{id}/budget` (participants) gives itemized costs and totals in USD ([ADR-0012](../docs/adr/0012-money-and-rounding.md), [ADR-0032](../docs/adr/0032-budget-view.md)):

- **Every item is one line in one group.** `confirmed` (the price the provider accepted), `in_progress` (a booking requested, pending or unknown: the accepted price, not confirmed) or `estimate` (nothing booked: the item's quote, with its validity).
- **Totals** per group and overall. The budget is compared with the overall total (`remaining` or `over_budget_by`), so an unresolved booking is never left out.
- **Derived values** follow the rules in [money.py](src/travel_planner/money.py): `used_percent` is rounded once to hundredths with halves up; `per_traveler` splits the total among the trip's travelers so the shares add up to it exactly. The rules are returned in `rules`.
- **Accepted terms become the item's terms.** Booking at terms the provider changed since the item was quoted updates the item (and its version), so the itinerary's total and the budget's agree.

Jobs live in the `jobs` table ([ADR-0006](../docs/adr/0006-postgres-job-queue.md), [queue.py](src/travel_planner/jobs/queue.py)): added in the same transaction as the booking, claimed with `FOR UPDATE SKIP LOCKED` under a 60-second lease, and taken over by another worker when the lease of a dead one runs out.

## Documents

A trip document is a PDF summary of the trip at one moment: itinerary, costs and booking statuses ([ADR-0015](../docs/adr/0015-trip-documents.md), [ADR-0033](../docs/adr/0033-document-generation.md)).

| Request | Who | Result |
| --- | --- | --- |
| `POST /api/trips/{id}/documents` | Editors | 202 with the document `waiting`; 200 with the same document if one with the same content is still being generated. |
| `GET /api/trips/{id}/documents` | Participants | Every document, newest first, with its status: `waiting`, `in_progress`, `ready` or `failed`. |
| `GET /api/trips/{id}/documents/{document}` | Participants | One document. |
| `POST /api/trips/{id}/documents/{document}/retry` | Editors | Generates a failed document again from the same snapshot (202). |
| `GET /api/trips/{id}/documents/{document}/file` | Participants | The PDF, only when ready and only if the stored file matches its recorded SHA-256. |

- **Frozen when requested.** The request reads the trip, items, costs and bookings in one consistent snapshot and stores it with the document. Later edits never change it; the PDF prints the moment, the trip version and a fingerprint of the content.
- **Ready means the whole file is stored.** The worker renders the snapshot, writes it under a temporary name, flushes it to disk and renames it into place; only then is the document marked ready with the file's checksum and size. A worker killed in between leaves the document in progress, and its job is taken over after the lease.
- **Failures are visible and retryable.** A file that cannot be stored is tried again with growing waits; after `DOCUMENT_MAX_TRIES` the document is `failed` with the cause and can be retried.
- **Damaged files are repaired.** A download whose file is missing or does not match its checksum is refused (503 `document_unavailable`) and the document is generated again from its snapshot. Rendering is deterministic, so the new file is byte for byte the original.
- **Orphans are swept.** Every hour each worker deletes partial files and files no document refers to, once they are an hour old.

## Live updates

`GET /api/trips/{id}/events` (participants) streams server-sent events about one trip ([ADR-0008](../docs/adr/0008-sse-live-updates.md), [ADR-0035](../docs/adr/0035-live-update-delivery.md)). Events are hints to refetch, never state:

| Event | Data | The client |
| --- | --- | --- |
| `ready` | `{}` | Refetches everything it shows. Sent first, after subscribing, so no later change is missed. |
| `trip.changed`, `item.changed`, `member.changed`, `booking.changed`, `document.changed` | `id`, `version` when the record has one, `deleted` for deletions | Refetches what the event names. |
| `resync` | `{}` | Refetches everything: notices may have been lost (the server's listening connection dropped, or the client fell more than 100 notices behind). |
| `access_lost` | `{}` | The stream ends: signed out, session expired, or removed from the trip. |

- **Sent by the database.** Triggers on trips, items, memberships, bookings and documents call `pg_notify` inside the writing transaction: a change is announced only once committed, whoever made it (API, worker, repair).
- **Every API process listens** on one connection (`travel-planner-live` in `pg_stat_activity`), checked every heartbeat and reopened with growing waits.
- **Permissions are rechecked** on every event and every heartbeat (`LIVE_HEARTBEAT_SECONDS`, 15). A comment line is sent every heartbeat so proxies keep the connection.
- **No replay.** A reconnecting client gets `ready` again and refetches. `retry: 3000` asks EventSource to wait 3 seconds before reconnecting.
- **Stopping the API** ends open streams at once instead of waiting for them.

## Assistant

A read-only assistant answers questions about a trip using the application's own data through an MCP server ([ADR-0018](../docs/adr/0018-read-only-mcp-server.md) to [ADR-0021](../docs/adr/0021-evaluations.md), [ADR-0034](../docs/adr/0034-assistant-implementation.md)). It needs `ANTHROPIC_API_KEY`; without it the endpoint answers 503 `assistant_not_configured`.

`POST /api/trips/{id}/assistant/messages` (participants, viewers included) takes `{"message": "...", "history": [...]}`, where `history` holds the earlier turns as `{"role", "text"}`, alternating and starting with the user; the server keeps no conversation. The answer is a stream of server-sent events:

| Event | Data |
| --- | --- |
| `text` | `{"text"}`: the answer as it is written. |
| `tool_call` | `{"id", "name", "input"}` |
| `tool_result` | `{"id", "name", "ok", "error"}` |
| `done` | Tool calls and token usage. The answer is complete. |
| `error` | `{"code", "message"}`: `refused`, `incomplete`, `too_many_steps`, `timeout`, `model_unavailable` or `assistant_failed`. Any text before it is an incomplete answer. |

- **MCP at `/mcp/`.** Streamable HTTP, stateless, from the official SDK. Tools: `list_my_trips`, `get_trip`, `get_budget`, `search_offers`, `get_offer`, `get_booking_statuses`. The assistant reaches it inside the API process with a bearer token that names the user and expires in minutes; no other client can get one.
- **Read-only.** No tool changes an itinerary, a trip or a booking. Tools other than `search_offers` read through a connection pool on which PostgreSQL rejects writes; a search stores only the provider's answer, as the search endpoint does.
- **The user's permissions.** Every tool runs the same use case and permission check as the REST API, as the user in the token. Asking about another trip by its id gets `trip_not_found`.
- **Limits.** `ASSISTANT_MAX_TOOL_ROUNDS` rounds of tool calls (8) and `ASSISTANT_TIMEOUT_SECONDS` for the whole answer (120); reaching either ends the stream with an `error`.
- **Model.** `ASSISTANT_MODEL` (`claude-opus-5-5`) with adaptive thinking at `ASSISTANT_EFFORT` (`medium`), the system prompt and tools cached, and the API's server-side fallback on refusals. Each answer logs `assistant.answer` with its outcome, tool calls and token usage.

## Migrations

Revisions live in [src/travel_planner/migrations/versions](src/travel_planner/migrations/versions) and are numbered. Every ORM model module is imported in [models.py](src/travel_planner/models.py), so autogenerate sees it:

```bash
uv run --env-file ../.env alembic revision --autogenerate --rev-id 0009 -m "describe the change"
```

Review the generated file before committing: autogenerate misses renames and data migrations. A test compares the models with the migrated schema, so a model change without its migration fails CI.

## Tests

```bash
uv run pytest   # needs Docker (PostgreSQL in testcontainers) and uv (starts ../provider-mock)
uv run mypy
uv run lint-imports
```

Each test that needs a database gets a new, empty one in a shared PostgreSQL container ([ADR-0022](../docs/adr/0022-testing-strategy.md)). Without Docker, set `TEST_POSTGRES_URL` to the `postgresql+asyncpg://` URL of an existing server, as a user allowed to create databases.

- `test_health.py`: liveness without a database; readiness with an unreachable database, before migrations, when current, and after a newer release migrated the schema.
- `test_migrations.py`: upgrade, downgrade and upgrade again; models match the migrations; four `travel-planner-migrate` processes started at once all succeed and leave one version row.
- `test_errors.py`: problem details for 404, 405 (with `Allow`), 422 and application errors; a 500 that logs the traceback without disclosing it; request id propagation and JSON request logs.
- `test_bookings.py`: the API, a worker and the provider mock as its own process. Also the budget: confirmed, in-progress and estimated amounts told apart, confirmed amounts that do not follow provider prices, unknown outcomes counted, accepted terms copied to the item, rounding of shares and percentages. A request sends nothing by itself and is confirmed by the worker; changed or unavailable terms request nothing; a price changing before the provider accepts; repeated and simultaneous requests and simultaneous workers for one item ending in one provider booking; a response lost after the provider committed (unknown, then reconciled); an outage of any length never becoming success or failure; a rate limit and the growing waits; pending outcomes that confirm or fail; every retry under the one stored key, checked by replaying it against the provider; nothing sent after the key retention; a real worker process killed mid-booking and resumed by another; one booking confirmed and another failed; held items; a removal racing a booking; permissions.
- `test_documents.py`: documents generated in the background with a visible status; repeated and simultaneous requests; edits after the request not reaching the document; deterministic rendering; a worker killed while writing; storage that fails until the document is failed, then a retry; deleted, truncated and altered files refused and regenerated byte for byte; the sweep of unreferenced files; permissions.
- `test_money.py`: the rounding rules, with every split of every total up to 30.00 among 1 to 20 travelers adding up exactly.
- `test_jobs.py`: the queue on PostgreSQL: a job existing only if its transaction commits, five workers racing for one job, a dead worker's job taken over after its lease, a worker that lost its lease unable to end the job, retries that do not count as failures, backoff and parking after repeated errors, keys that prevent duplicates.
- `test_itinerary.py`: against the provider mock running as its own process, with failures injected through its control API. Items carry the provider's schedule and price; the same offer added by six editors at once becomes one item; different offers added at once never conflict; an unavailable, rate-limited, too-slow or unreachable provider gets a prompt 503 and saves nothing; viewers and nonparticipants change nothing; eight simultaneous moves or removals of one item, of which exactly one is saved; items removed by someone else; every warning; a refresh that reports a changed price.
- `test_itinerary_rules.py`: the warning rules and position arithmetic as pure functions, including which categories conflict and 300 splits of the same gap.
- `test_search.py`: against the provider mock process. Price, schedule, availability and restrictions labelled as estimates; defaults taken from the trip; one supplier failing or timing out leaves the others' results listed and names it; no matches is `empty`, not a failure; no supplier answering, a rate limit, a provider slower than the timeout or unreachable is a prompt 503 that stores nothing; a stored answer reused by another participant from another process and not across trips or after its window; a partial answer not reused; six identical searches at once sharing one provider call; answers deleted after a day; ranking against the itinerary and budget; nonparticipants unable to tell a search from a missing one.
- `test_assistant.py`: a scripted model drives the real loop, MCP client and server, tokens, database and provider mock (ADR-0021). The tools the model sees are exactly the read-only set; results go back to the model and are streamed as events; all six tools answer in one round and only a search snapshot is stored; a viewer can ask; a nonparticipant cannot; every tool refuses a trip the user does not participate in; a tool the server does not have, invalid arguments and a provider that does not answer come back as errors; the tools' connections cannot write; too many rounds, a timeout, a refusal, a cut-off answer and an unreachable model end with an error event, never `done`; the MCP endpoint rejects missing, malformed and foreign tokens; tokens expire and cannot be altered.
- `evals/test_assistant_model.py`: the model-backed evaluation, deselected unless `-m model` (see [Evaluations](../README.md#evaluations)).
- `test_live.py`: streams read from a real uvicorn server while other API instances and the worker make changes. `ready` first; each kind of change announced with only its identifiers; rolled-back changes announce nothing; other trips' changes are not sent; only participants subscribe; a removed participant's stream ends at once and a signed-out one by the next heartbeat; terminating the listening connection in PostgreSQL makes streams `resync` and recovers; stopping the server ends streams at once; a slow client gets one `resync` instead of a backlog.
- `test_ranking.py`: the order and the reasons as a pure function: budget before conflicts before price, a stay never conflicting with an event, expired quotes flagged, unavailable offers counted.
- `test_trips.py`: creating a trip and finding it again from another session and process; invalid input explained with nothing saved; each request tried as viewer, editor and organizer against the permission matrix; a nonparticipant getting the same answer as for a missing trip; sharing by email, changing a role, and removal taking effect on the next request; the organizer fixed, also in the database; `If-Match` missing, malformed and stale; eight simultaneous changes to one version, of which exactly one is saved.
- `test_policy.py`: the permission matrix of ADR-0017 row by row; the USD wire format.
- `test_access.py`: sign-in and the current user; a session that survives an API restart, ends at sign-out even for a copied token, and expires; only the token's hash is stored; cookie attributes; the CSRF header; the development login disabled; the seed command run twice and refused where the login is off.
- `test_config.py`: settings from the environment, validation of `DATABASE_URL`, secrets kept out of `repr`.
