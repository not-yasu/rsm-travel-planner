# ADR-0032: The budget view and accepted terms on the item

- Status: Accepted
- Date: 2026-12-12

## Context

US-05 asks for itemized costs and a clear total in USD that distinguish estimates from confirmed booking prices, reproducible rounding, and confirmed prices that stay understandable after provider prices change. ADR-0012 sets the representation and the rounding rule and names three groups: confirmed, estimated and at risk. Two things were left open: where the view is computed, since `trips` sits below `bookings` and cannot read bookings (ADR-0002), and what an item shows after a person books it at terms the provider changed since the item was quoted. Until now the item kept its old quote while the booking carried the accepted price, so the itinerary's total and the booked amount disagreed.

## Decision

- **`GET /api/trips/{id}/budget`, in the `bookings` package.** It is the one module that sees both items and bookings. Items, bookings and the database clock are read in one `REPEATABLE READ` transaction, so a booking confirmed in between is neither counted twice nor missed.
- **Every item counts once, in one group:**
  - `confirmed`: its booking is confirmed; the amount is the price the provider accepted.
  - `in_progress`: its booking is `requested`, `submitting`, `pending` or `unknown`; the amount is the price the user accepted, marked `not_confirmed`.
  - `estimate`: no booking holds it (none yet, or the last one booked nothing); the amount is the item's quote, with its validity and whether that has passed.
- **The budget is compared with the sum of the three.** An unresolved booking may already be paid for, so it is never left out of what may be spent. Each group's subtotal is shown.
- **Derived values use the money module's rules, once, at the end.** The percentage of the budget is rounded to hundredths with halves away from zero. The share per traveler splits the total among the trip's travelers with the largest-remainder method: the shares add up to the total exactly and differ by at most one cent, the extra cents going to the first shares. The rules are returned with the view.
- **A booking request makes the accepted terms the item's terms.** In the transaction that records the booking, while the item's row is locked, the item takes the accepted revision, price and validity, and its version increases. When the terms are the ones already quoted nothing changes. Item and booking then always agree, and the itinerary's total equals the budget's.

## Alternatives considered

- **A `budget` module above `trips` and `bookings`.** Separate responsibilities, but another module, layer and import contract for about a hundred lines.
- **Adding confirmed amounts to the itinerary response.** One call for the frontend, but `trips` would have to import `bookings`, against the layers.
- **Comparing only confirmed and estimated amounts.** Simpler, but it would report room in the budget while an unknown booking may already have been charged.
- **Two comparisons (committed and projected).** More information, but two "remaining" figures to interpret.
- **Keeping the item's quote and using the booking's price only in the budget.** The item would not change as a side effect, but the itinerary and the budget would show two prices for one thing.
- **Refusing to book at terms other than the item's.** No side effect, but a second 409 and an extra step right after the person accepted the new terms.

## Consequences

- Requesting a booking at changed terms changes the item's version: a client holding the old one gets 412 on its next edit and must reload, as for any other change.
- The itinerary's `costs` stay as they were (sums of item prices) and agree with the budget's total; the split by certainty is only in the budget view.
- The assistant's `get_budget` tool (ADR-0018) can return this view as it is.
- The share per traveler uses the trip's travelers; an option quoted for another number of travelers still counts at its own price.
