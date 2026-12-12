# Provider mock

A stateful mock of the external travel provider described by [docs/assignment/openAPI.json](../docs/assignment/openAPI.json), which is used unchanged. The public contract is served under `/v1`. A separate control API under `/_control` reproduces failure scenarios; the application never calls it ([ADR-0011](../docs/adr/0011-provider-mock.md)).

## Running it

With uv (from this directory):

```bash
uv sync
uv run provider-mock                      # http://127.0.0.1:4010/v1
uv run --env-file ../.env provider-mock   # with the settings from the repository's .env
```

With Docker:

```bash
docker build --tag provider-mock .
docker run --rm --publish 4010:4010 --volume provider-mock-data:/data \
  --env PROVIDER_MOCK_CONTROL_TOKEN=local-control-token provider-mock
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `PROVIDER_MOCK_TOKENS` | `travel-demo-token` | Comma-separated bearer tokens accepted on `/v1`. Each token is a separate caller: bookings, references and idempotency keys are scoped to it. |
| `PROVIDER_MOCK_CONTROL_TOKEN` | unset | Token for `/_control` (header `X-Control-Token`). The control API is disabled when unset. |
| `PROVIDER_MOCK_DATABASE_PATH` | `data/provider-mock.sqlite3` | SQLite file holding bookings, idempotency records, quotes and faults. |
| `PROVIDER_MOCK_QUOTE_TTL_SECONDS` | `900` | Validity of a quote (`validUntil` = quote time + TTL). |
| `PROVIDER_MOCK_HOST`, `PROVIDER_MOCK_PORT` | `127.0.0.1`, `4010` | Listening address (the image uses `0.0.0.0`). |

`GET /healthz` reports liveness without authentication.

## Fixture catalogue

The catalogue lives in [src/provider_mock/catalog.py](src/provider_mock/catalog.py). Offers are generated from it for **any future date** relative to the mock clock, so searches never run out of fixture dates; offers that start at or before the current mock time are not returned, and are unavailable when requested directly.

Locations match case-insensitively. Destinations: **Lisbon, Barcelona, Rome**. Transport origins: **London, Madrid, Lisbon, Barcelona, Rome**.

| Supplier | Name | Categories |
| --- | --- | --- |
| `supplier-a` | Atlas Travel | accommodation, transport |
| `supplier-b` | Beacon Stays | accommodation, activity |
| `supplier-c` | Compass Journeys | transport, activity |

| Category | Products |
| --- | --- |
| Accommodation | Per night, for the whole party up to a capacity. Lisbon: Alfama Riverside Hotel ($140.00, up to 2), Baixa Family Suites ($215.00, up to 5), Belem Garden Guesthouse ($89.50, up to 3). Barcelona: Eixample Central Hotel ($165.00, up to 2), Gracia Apartment ($198.00, up to 6, minimum 2 nights). Rome: Trastevere Inn ($132.00, up to 2), Monti Residence ($176.25, up to 4). Check-in 15:00, check-out 11:00. |
| Transport | Daily flights and trains, priced per traveler, up to 9 travelers: London ⇄ Lisbon, Madrid ⇄ Lisbon, London ⇄ Barcelona, Madrid ⇄ Barcelona, London ⇄ Rome, Lisbon → Barcelona, Barcelona → Rome, Rome → Lisbon. |
| Activity | Daily or weekly, priced per traveler. Lisbon: Alfama walking tour, fado dinner show (Wednesday to Sunday), Sintra day trip. Barcelona: Sagrada Familia visit, tapas walk. Rome: Colosseum tour, Vatican Museums (Monday to Saturday). |

Every price in a response is the **total** for the party and the whole stay, segment or activity, as the contract requires: three nights at the Alfama Riverside Hotel for two travelers is `420.00`.

An accommodation search returns one stay per property covering the whole window (check-in on `startsOn`, check-out on `endsOn`). Transport and activity searches return every departure or session inside the window. A search window may span at most 30 days.

Offer ids encode the offer, so any id from a search can be requested again later:

```text
<product>_<YYYYMMDD>[_<YYYYMMDD>]_p<travelers>
hotel-lis-alfama_20300610_20300613_p2      check-in, check-out, party of 2
flight-a-lon-lis-0710_20300610_p2          departure date (origin local time)
```

## Behavior

- **Quotes.** Each offer has a quote with a revision and a `validUntil` deadline (15 minutes by default). The revision changes whenever the price, availability or deadline changes. An expired quote is refreshed with a new revision when the offer is requested or searched again.
- **Bookings.** `POST /bookings` resolves the caller's `Idempotency-Key` first: the same request replays the booking (200), a different request is `IDEMPOTENCY_CONFLICT`. Then a used `clientReference` is `REFERENCE_CONFLICT`; then the expected revision, price and deadline are compared with the current quote (`OFFER_CHANGED`), and availability is checked (`OFFER_UNAVAILABLE`). All of it happens in one serialized SQLite transaction, so concurrent identical requests create exactly one booking.
- **Outcomes.** New bookings are `confirmed` unless the control API schedules `pending` or `failed` outcomes. A pending booking resolves at its scheduled time (or when resolved through the control API); final outcomes never change.
- **Durability.** SQLite in WAL mode with `synchronous=FULL`: a booking is on disk before its response is sent, and survives restarts. Idempotency keys are kept until a deliberate reset.
- **Errors** use the contract's `Error` body with a `requestId`, also returned in the `X-Request-Id` header and written to the log.

Where the contract leaves room for interpretation, the choices are recorded in [docs/assumptions.md](../docs/assumptions.md) (Q-010 to Q-013).

## Control API

All endpoints require the `X-Control-Token` header. `GET /_control/state` shows the clock, armed faults, the booking outcome policy, offer overrides and booking counts.

| Endpoint | Body | Effect |
| --- | --- | --- |
| `PUT /_control/clock` | `{"now": "2030-06-01T12:00:00Z", "frozen": true}` | Set the mock clock; it keeps running unless frozen. |
| `POST /_control/clock/advance` | `{"seconds": 900}` | Move the clock forward, for example past a quote's `validUntil`. |
| `PUT /_control/suppliers/{id}/fault` | `{"mode": "unavailable" \| "timeout" \| "rate_limited" \| "slow", "delayMs": 0, "retryAfterSeconds": 1, "times": null}` | Make one supplier fail or slow down during searches. `times` limits how many searches it affects. |
| `PUT /_control/operations/{operationId}/fault` | `{"mode": "unavailable" \| "rate_limited" \| "slow" \| "hang_after_commit", ...}` | Fail (503/429) or delay a whole operation. `hang_after_commit` (createBooking only) commits the booking and then holds the response for `delayMs`, so a client with a shorter timeout loses it. |
| `DELETE /_control/faults` | | Clear every fault. |
| `PUT /_control/booking-outcome` | `{"status": "pending", "pendingSeconds": 30, "resolvesTo": "failed", "times": 1}` | Outcome of the next bookings. Without `pendingSeconds`, a pending booking waits for an explicit resolution. |
| `DELETE /_control/booking-outcome` | | Back to immediate confirmation. |
| `PUT /_control/offers/{offerId}` | `{"price": "455.00", "available": false}` | Change an offer's terms; its next quote gets a new revision. |
| `DELETE /_control/offers/{offerId}` | | Restore the catalogue terms. |
| `POST /_control/bookings/{bookingId}/resolve` | `{"status": "confirmed" \| "failed"}` | Resolve a pending booking (409 if already final). |
| `POST /_control/reset` | | Delete bookings, idempotency records, quotes, overrides and faults, and restore the real clock. |

### Reproducing scenarios

```bash
MOCK=http://127.0.0.1:4010
AUTH="Authorization: Bearer travel-demo-token"
CTL="X-Control-Token: local-control-token"
JSON="Content-Type: application/json"

# Partial search: one supplier down.
curl -X PUT $MOCK/_control/suppliers/supplier-b/fault -H "$CTL" -H "$JSON" -d '{"mode":"unavailable"}'
curl -X POST $MOCK/v1/offers/search -H "$AUTH" -H "$JSON" \
  -d '{"category":"accommodation","destination":"Lisbon","startsOn":"2030-06-10","endsOn":"2030-06-13","travelers":2}'

# Price changed after the user reviewed it: the booking is rejected with OFFER_CHANGED.
curl -X PUT $MOCK/_control/offers/hotel-lis-alfama_20300610_20300613_p2 -H "$CTL" -H "$JSON" -d '{"price":"455.00"}'

# Quote expired: move the clock past validUntil.
curl -X POST $MOCK/_control/clock/advance -H "$CTL" -H "$JSON" -d '{"seconds":900}'

# Booking accepted but the response is lost: the client times out, the booking exists.
curl -X PUT $MOCK/_control/operations/createBooking/fault -H "$CTL" -H "$JSON" \
  -d '{"mode":"hang_after_commit","delayMs":30000,"times":1}'

# Pending booking that fails 30 seconds later.
curl -X PUT $MOCK/_control/booking-outcome -H "$CTL" -H "$JSON" \
  -d '{"status":"pending","pendingSeconds":30,"resolvesTo":"failed","times":1}'

# Rate limiting with Retry-After.
curl -X PUT $MOCK/_control/operations/getOffer/fault -H "$CTL" -H "$JSON" \
  -d '{"mode":"rate_limited","retryAfterSeconds":5,"times":2}'
```

## Tests

```bash
uv run pytest   # behavior tests and the contract check
uv run mypy     # strict type checking
```

- `test_contract.py` runs [Schemathesis](https://schemathesis.readthedocs.io/) against the supplied contract: generated requests for every operation, checking status codes, content types, headers and response schemas.
- `test_bookings.py` covers concurrent identical requests (exactly one booking), concurrent requests sharing a reference, replays after the quote changed, outcomes that never reverse, caller scoping, a restart on the same database, and a booking committed before its response was lost.
- `test_search.py` and `test_offers.py` cover party and date fit, complete, partial, empty and failed searches, rate limiting, quote expiry and revisions.

## Limitations

- Requests are serialized by SQLite's write lock. That is the simplest correct way to make booking creation atomic, and plenty for a mock, but it is not a throughput design.
- A lost response is simulated by holding the response after the commit, not by resetting the TCP connection.
- The clock is shared by all callers, and faults apply to every caller.
