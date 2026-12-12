# ADR-0029: Itinerary items as provider offers with quoted terms

- Status: Accepted
- Date: 2026-12-12

## Context

US-04 asks that editors add, remove and arrange options; that selected options show their schedules and costs; that the application identify missing information, expired prices and relevant schedule conflicts; and that it explain any simplified scheduling rules. US-06 asks that concurrent edits never silently discard saved changes. ADR-0009 gives each item its own version and a fractional position, computes warnings on read, and ADR-0013 says an offer's terms are refreshed with `GET /offers/{id}` when it is added. This record settles what an item is, what "missing information" means, how duplicates and ordering work, and how provider failures surface.

## Decision

- **An item is a provider offer.** Adding one takes an offer id, reads the provider's current terms and stores a copy: title, schedule, party size, price, revision, availability, `validUntil`, restrictions and when they were quoted. There are no free-form entries.
- **The provider's local time is kept.** Each instant is stored as `timestamptz` plus the provider's UTC offset in minutes, so the item shows the local time at the place and belongs to the local day the provider gave.
- **Prices are estimates.** Every item says `price_status: "estimate"`. Its terms change only through an explicit refresh (`POST .../items/{item}/quote`), which reports which terms changed and bumps the item's version. A refresh needs no `If-Match`: it writes what the provider says now, not a choice made on a possibly stale screen.
- **One item per offer per trip.** A unique constraint on `(trip_id, offer_id)` and `INSERT ... ON CONFLICT DO NOTHING`: repeating the request, or two editors adding the same offer at once, yields the same single item (201 for the request that created it, 200 otherwise). Additions need no precondition and never conflict.
- **Unavailable or unknown offers are not added** (409 and 422). An item whose offer later becomes unavailable, or disappears at the provider, stays visible and flagged.
- **Order.** `position` is an unbounded `NUMERIC`. A new item goes last; a move (`PATCH` with `after`) gives the item the midpoint of its new neighbours and writes only that row.
- **Moving and removing require `If-Match`** with the item's version, checked in the conditional `UPDATE` or `DELETE` itself: 412 with the current item when stale, 428 when missing, 404 when someone else removed it.
- **Provider calls happen outside database transactions.** Permissions are checked before the call and again in the transaction that writes. Every call has a timeout (`PROVIDER_TIMEOUT_SECONDS`, 5 by default). No answer, a late one, a rate limit or a malformed body all become 503 `provider_unavailable` with `Retry-After` (the provider's own when it sent one), and nothing is saved.
- **Warnings, computed on every read from the stored items and the database clock:**

| Code | Meaning |
| --- | --- |
| `price_expired` | The quote's `validUntil` has passed; refresh it. |
| `offer_unavailable` | The provider no longer offers it. |
| `schedule_overlap` | Two of transport and activities overlap, or two accommodations do (Q-007). |
| `outside_trip_dates` | The item's local dates fall outside the trip's dates. |
| `night_without_accommodation` | A night between the trip's start and end dates has no accommodation. |
| `no_transport` | The itinerary has no transport. |
| `over_budget` | The estimated total exceeds the budget. |

  The response also carries the rules in words (`rules`), the instant they were evaluated (`as_of`) and exact cost totals (`costs`).

## Alternatives considered

- **Free-form items next to offers.** A fuller plan, but two kinds of item with different rules, and invented costs that would have to be kept apart from provider prices.
- **Allowing the same offer twice, or rejecting it with 409.** The first lets a double click double the cost and later allow two bookings of one offer; the second makes the client treat as an error a state that is already what it wanted.
- **String rank keys or renumbered integers.** String keys need a hand-written midpoint algorithm for the same guarantee; integers rewrite many rows per move, each of which could conflict with someone's version.
- **Only expired, unavailable and overlapping warnings.** Fewer rules to explain, but "missing information" would be nearly unaddressed.
- **Refreshing terms automatically on read.** Always current, but every read would depend on the provider, and a price would change under the user without an action of theirs.
- **Adding from the stored search snapshot without calling the provider.** Works while the provider is down, but would record terms that may already be stale as if they were current.

## Consequences

- The itinerary can be read, reordered and pruned while the provider is down; only adding and refreshing need it.
- A price shown in the itinerary may be out of date until someone refreshes it; it is labelled an estimate and flagged once its validity passes. Booking will validate the current terms again (ADR-0010).
- Two moves into the same gap at the same instant can produce equal positions; the order then falls back to the item id, and either item can be moved again.
- Repeatedly splitting the same gap adds a digit to the position each time. `NUMERIC` holds thousands of digits, so renumbering is a maintenance task, not a correctness requirement.
- The coverage rules are simplifications: they cannot know that someone stays with friends or arrives by car. They produce warnings, never errors.
