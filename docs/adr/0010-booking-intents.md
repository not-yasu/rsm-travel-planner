# ADR-0010: Booking intents executed by the worker

- Status: Accepted
- Date: 2026-12-10

## Context

US-07 requires an explicit user action, a check of current price and availability, confirmation of changed terms, and that an unavailable option is never shown as booked. US-08 requires distinguishing pending, confirmed, failed and locally unknown outcomes, retries that do not duplicate bookings within the provider's guarantees, reconciliation through the provider contract, and that interruptions never erase confirmed bookings or turn uncertainty into success.

The provider contract (`POST /bookings`) validates the expected revision and price atomically, deduplicates by `Idempotency-Key` per caller (retained for at least seven days), rejects a reused `clientReference` with a new key, and offers `GET /bookings/by-reference/{clientReference}` for reconciliation. A transport failure is not proof of rejection.

## Decision

1. The user reviews current terms (`GET /offers/{id}`) and confirms explicitly.
2. One transaction records a **booking intent** and its job (ADR-0006). The intent stores the accepted revision and price, the offer snapshot, a `client_reference` of the form `trip-{trip}-item-{item}-attempt-{n}` and an idempotency key for that attempt. A partial unique index allows one active intent per itinerary item, so repeated clicks return the same intent.
3. The worker marks the intent `submitting` and calls `POST /bookings` with the intent's key. Outcomes:

| Provider response | Local status | Next step |
| --- | --- | --- |
| 201 or 200 replay | `pending`, `confirmed` or `failed` | Poll `GET /bookings/{id}` with backoff while `pending` |
| 409 `OFFER_CHANGED` | `needs_confirmation` | Show the current terms; a confirmation creates a new attempt with a new key and reference |
| 409 `OFFER_UNAVAILABLE` | `rejected` | Nothing was booked; the user picks another option |
| 409 `IDEMPOTENCY_CONFLICT` or `REFERENCE_CONFLICT` | `unknown` | Look up by reference and raise an alert: it indicates a bug |
| 429 | unchanged | Retry after `Retry-After` |
| 503, timeout or lost connection | `unknown` | Retry with the **same** key, then look up by reference |

Rules:

- `unknown` never becomes success without a provider response that proves it. A 404 from the lookup does not prove rejection, because an in-flight create may still complete, so the intent stays `unknown` and is retried with the same key.
- Terminal states (`confirmed`, `failed`, `rejected`) never change. A `failed` booking is not retried with the same key; a new attempt requires a user action.
- Each itinerary item has its own intent. When one succeeds and another fails, both outcomes stay visible with their next steps; there is no rollback across suppliers (out of scope).
- Every transition is appended to `booking_events` with its cause, attempt and request ids. History is never rewritten.
- Unresolved intents are retried within the provider's seven-day idempotency retention; beyond it they are flagged for manual review.

## Alternatives considered

- **Synchronous call inside the user's request, with background reconciliation on failure.** Faster feedback in the happy path, but two code paths for the same operation, and requests held open for the provider's latency.
- **A workflow engine (Temporal).** Durable execution and retries out of the box, but a cluster to operate for a single idempotent call per booking.

## Consequences

- A crash at any point leaves a persisted intent that another worker resumes.
- Users see "requested" immediately and the outcome through live updates (ADR-0008).
- Retrying a booking intent cannot create a second booking within the provider's guarantees.
- The UI distinguishes a failed or rejected request from an unresolved one.
