# ADR-0009: Optimistic concurrency per resource

- Status: Accepted
- Date: 2026-12-10

## Context

US-06 requires that concurrent edits never silently discard saved changes, that each participant can tell whether their change was saved, and that an affected participant can understand and resolve a conflict while permissions and trip consistency are preserved. Live collaborative editing is optional.

## Decision

- The trip and each itinerary item carry their own `version`.
- Edits are small commands:
  - Adding an item needs no precondition; concurrent additions never conflict.
  - Updating, moving or deleting an item, and updating the trip, require `If-Match` with the version the user saw.
- Writes are conditional: `UPDATE … SET …, version = version + 1 WHERE id = :id AND version = :expected`. No updated row means a conflict.
- A stale version returns **412 Precondition Failed** with the current representation and who changed it and when. A missing `If-Match` returns **428 Precondition Required**, so no client can overwrite blindly. Editing an item that someone else deleted returns 404 with an explanation.
- Ordering uses a per-item fractional position key, so moving one item touches only that item.
- Derived warnings (schedule overlaps, missing information, expired prices, budget) are computed on read, so they never go stale.
- Every command re-checks the caller's permissions (ADR-0017).

## Alternatives considered

- **Last write wins.** Silently discards changes; it violates US-06 directly.
- **A single version for the whole trip.** Simplest, but any two concurrent edits conflict, even on unrelated items.
- **Pessimistic edit lease.** No data conflicts, but it blocks other editors and leaves stale locks when a tab closes.
- **CRDT-based live editing.** Optional in the PRD and complex; automatic merging can also produce invalid plans that nobody chose.

## Consequences

- More endpoints than a single "save trip" call.
- The UI shows, per change, whether it was saved, and on conflict offers to keep the other version or reapply the user's change on top of it.
- No long-held locks: a conditional update by primary key is cheap regardless of load.
