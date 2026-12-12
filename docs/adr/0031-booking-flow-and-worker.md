# ADR-0031: Booking requests, the worker's steps and held items

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0010 defines the booking intent, its statuses and how each provider response is handled; ADR-0006 defines the job queue. Building them needed decisions those records leave open: how the user's consent to the current terms is expressed (US-07), what happens to an itinerary item that has a booking, in which order the worker looks a booking up and sends it, when automatic retries stop, and which parts of ADR-0006 are built now.

## Decision

**Requesting a booking**

- `POST /api/trips/{trip}/items/{item}/bookings` carries the `revision` and `price` on the user's screen. Sending them is the explicit action and the consent.
- The request reads the provider's current terms (`GET /offers/{id}`) before recording anything. If the option is unavailable, or its revision or price differ from the ones sent, the answer is 409 (`offer_unavailable`, or `terms_changed` with the current terms) and nothing is recorded. If the terms cannot be read, 503 and nothing is recorded.
- Otherwise one transaction marks the item as held, records the booking (`requested`) with its `client_reference` and idempotency key, its first history event and its job, and the answer is 202. Nothing is sent to the provider during the request.
- An item with a booking in progress or confirmed returns that booking (200) instead of creating another. Requests for the same item are serialized by a row lock on the item; a partial unique index on bookings is the backstop.
- The provider validates the expected revision and price again, atomically, when the worker sends the request. A change in between ends the attempt as `needs_confirmation`.

**Held items**

- While an item has a booking in progress or confirmed it is `held`: it cannot be removed or re-quoted (409 `item_booked`), so a confirmed booking never disappears from the plan and its price never follows the provider's. It can still be moved. The condition is part of the `DELETE` and `UPDATE` statements themselves.
- A booking that booked nothing (`failed`, `rejected`, `needs_confirmation`) releases the item. Cancelling a confirmed booking is out of scope, so a confirmed item stays held.
- The booking keeps its own snapshot of the accepted offer and price, replaced by the provider's accepted snapshot once it has one. Booking records outlive an item removed after a failure.

**The worker's step for one booking** (`booking.advance`, safe to run any number of times)

| Local status | Step |
| --- | --- |
| `requested` | Mark `submitting`, commit, then `POST /bookings` with the stored key. |
| `submitting`, `unknown` | A request may have been sent: `GET /bookings/by-reference/{ref}` first. If it finds nothing and the retry window is open, `POST /bookings` again with the same key. |
| `pending` | `GET /bookings/{id}`. |

- The status is committed before the call and the outcome after it; no transaction is open during a provider call.
- A provider booking is adopted as it is: `confirmed`, `failed` (with the provider's reason) or `pending`.
- No usable answer leaves a `pending` booking `pending` and makes anything else `unknown`. A 429 changes nothing and is retried after `Retry-After`.
- Retries wait 5 seconds, doubling up to 5 minutes (`BOOKING_RETRY_BASE_SECONDS`, `BOOKING_RETRY_MAX_SECONDS`). `POST .../bookings/{id}/check` brings the next one forward.
- **Retry window.** For `BOOKING_RECONCILE_DAYS` (7, the provider's minimum retention of idempotency keys) after the request. Beyond it the creating request is never sent again, because a forgotten key could create a second booking; the booking is only looked up. If that settles nothing it keeps its status, is flagged `needs_review` and automatic checks stop. `IDEMPOTENCY_CONFLICT` and `REFERENCE_CONFLICT` are flagged the same way at once.

**The queue (ADR-0006), as built**

- Built: jobs inserted in the transaction that causes them; claims with `FOR UPDATE SKIP LOCKED`; a lease after which another worker takes the job over; every write by a worker conditional on the claim it holds, so a worker that lost its lease cannot end the job; backoff with jitter for unexpected errors, and parking as `failed` after eight in a row; a key that brings a waiting job forward instead of duplicating it.
- Not built yet: `LISTEN/NOTIFY` (workers poll every `WORKER_POLL_SECONDS`, 1 by default), lease renewal (a handler is cut off before its lease ends instead; booking steps are one HTTP call bounded by the provider timeout) and per-kind concurrency limits (there is one kind). They are added with the first job that needs them.
- Finished jobs are deleted when they finish, not purged on a schedule.

## Alternatives considered

- **A stored quote with an id, booked in a second step.** An explicit record of what was shown, but another table and another state that expires, for a check the provider repeats anyway.
- **Booking with the item's stored terms, without a body.** Simplest, but the user could be looking at a stale screen and the server could not tell.
- **Letting held items be removed, leaving the booking on its own.** The itinerary stays freely editable, but confirmed costs would have no item, and budget and documents would need a second source.
- **Sending again before looking up.** One call fewer when nothing was sent, but after the retry window it is unsafe, and during it a lookup answers without depending on the offer's current terms.
- **A fixed number of retries.** Bounded load, but it gives up while the provider would still deduplicate the request.
- **Calling the provider in the request and reconciling in the background only on failure.** Faster feedback when all goes well, but two code paths for one operation (ADR-0010).

## Consequences

- The user sees `requested` at once and reads the booking again for its outcome; live updates (ADR-0008) will push it.
- The terms are read from the provider twice (request and worker). The first read gives the user an immediate answer when they changed; the second is the atomic one.
- A booking killed mid-call is resumed after the job's lease (60 seconds) by whichever worker claims it, through the same lookup-then-replay step.
- Polling adds up to a second before a requested booking is sent.
- A confirmed booking made by mistake keeps its item held until cancellation exists.
