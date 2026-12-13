# ADR-0012: Money representation and rounding

- Status: Accepted
- Date: 2026-12-10

## Context

All budgets, offers, bookings and documents use USD. US-05 requires itemized costs and totals that match the selected options, a clear distinction between estimates and confirmed prices, documented rounding rules with reproducible results, and confirmed prices that stay understandable after provider prices change. The provider sends amounts as strings with exactly two decimals, and each offer price covers all travelers and the whole segment, stay or activity.

## Decision

- `Decimal` in Python, `NUMERIC(12,2)` in PostgreSQL, and decimal strings such as `"420.00"` in JSON, matching the provider's `Money` schema. Floats are rejected at every boundary.
- One `money` module holds the arithmetic and the only rounding rule.
- Sums of provider amounts are exact and never rounded.
- Rounding applies only to derived values (a per-traveler share, a percentage of the budget), once, at the end, with `ROUND_HALF_UP` to cents.
- Splitting a total uses the largest-remainder method, so the parts always add up to the total (100.00 / 3 → 33.34 + 33.33 + 33.33).
- Offer prices are never multiplied by nights or travelers.
- The budget view separates **confirmed** amounts (from the immutable booking snapshot), **estimated** amounts (selected options not yet booked) and amounts **at risk** (pending or unknown bookings).

## Alternatives considered

- **`ROUND_HALF_EVEN`.** Avoids bias when rounding many values, but sums here are exact and few values are rounded, and users expect 0.125 to round to 0.13.
- **Integer cents.** Rules out fractional cents and is common in payment systems, but the provider and the API both use decimal strings, so every boundary would need a conversion.
- **Floats.** Inexact for decimal fractions.

## Consequences

- Rounding is reproducible and covered by example and property-based tests (the parts of a split always sum to the total and differ by at most one cent).
- Price changes at the provider never alter confirmed amounts.
