# ADR-0017: Central authorization policy

- Status: Accepted
- Date: 2026-12-10

## Context

US-02 requires that organizers grant view or edit access, that viewers cannot change the trip, request bookings or start document generation, and that nonparticipants cannot access a trip or its documents. Permissions must apply to "direct application requests, status subscriptions, and assistant tools—not just visible controls". US-12 adds that a trip identifier alone grants nothing.

## Decision

- One policy function, `authorize(user, trip, action)`, called by every use case regardless of channel: REST, SSE, document download, MCP tool and worker-triggered actions.
- Listing queries always filter by membership.
- Permission matrix:

| Action | Viewer | Editor | Organizer |
| --- | --- | --- | --- |
| Read trip, itinerary, costs and statuses | ✓ | ✓ | ✓ |
| Search options and use the assistant | ✓ | ✓ | ✓ |
| Subscribe to live updates | ✓ | ✓ | ✓ |
| Download documents | ✓ | ✓ | ✓ |
| Edit the itinerary | — | ✓ | ✓ |
| Request bookings | — | ✓ | ✓ |
| Generate documents | — | ✓ | ✓ |
| Edit destinations, dates and budget | — | — | ✓ |
| Manage participants | — | — | ✓ |

- A nonparticipant receives **404**, so the existence of a trip is not revealed. A participant without the required role receives **403** with an explanation.

The PRD does not say whether editors may change destinations, dates and budget; this decision assumes they may not (see `docs/assumptions.md`).

## Alternatives considered

- **Row-level security in PostgreSQL as a second layer.** Strong defence in depth, but it needs the user set per transaction (with care under connection pooling), policies maintained in migrations and a bypass role for the worker. A candidate once more people change the code.
- **Per-route FastAPI dependencies only.** Explicit per endpoint, but covers HTTP routes only; SSE, MCP and worker paths would need separate checks.

## Consequences

- One place to read and change the rules.
- A matrix test (role × action × channel) verifies that every channel enforces them.
- Revoking access takes effect on the user's next action; open streams are closed and MCP tools re-check membership on every call.
