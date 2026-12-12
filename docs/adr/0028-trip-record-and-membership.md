# ADR-0028: Trip record, a single organizer and sharing by email

- Status: Accepted
- Date: 2026-12-12

## Context

US-01 asks that a trip record one or more destinations, dates and a budget in USD. US-02 asks that an organizer give other participants view or edit access. ADR-0009 gives the trip its own version and ADR-0017 defines who may do what, but neither says how destinations are stored, how many organizers a trip has, or how the organizer names the person to add. The PRD allows simplifying how participants are added.

## Decision

- **Destinations are an ordered list on the trip.** A `text[]` column in `trips`, edited with the name, dates and budget under the trip's single version: one row, one `If-Match`.
- **One organizer: the creator.** Creating a trip and making its creator the organizer happen in one transaction. Only `viewer` and `editor` can be granted. The organizer can be neither changed nor removed, by the API (409) or directly in the database (a partial unique index allows one organizer row per trip).
- **Sharing by email.** `POST /api/trips/{id}/members` takes an email and a role, and the user must already exist. The request grants access or changes it, so repeating it is harmless.
- **Membership is not versioned.** Granting and removing access are single atomic statements with no lost-update case, so they need no `If-Match` and do not change the trip's version.
- **Dates are calendar dates.** `start_date` and `end_date` have no time or zone; they describe days at the destination. Instants (offers, quotes, bookings) stay timezone-aware.
- **Modules.** `access` owns `trip_members` and `authorize()`; `trips` owns `trips` and calls `access` through its exported functions inside its own transaction. import-linter keeps `trips` from importing the internals of `access`, and `access` from importing `trips` at all.

## Alternatives considered

- **A `trip_destinations` table.** Room for per-destination dates or codes, but more tables, endpoints and concurrency rules for something the PRD only asks to record. A later migration can split the list if that need appears.
- **Several organizers, at least one.** More flexible, but "at least one" must be protected against two organizers leaving at once, and the PRD only describes granting view and edit access.
- **Adding participants by user id.** Unambiguous, but the client would need an endpoint listing every user, which neither scales nor is private.
- **Checking membership in the trips module with a join.** One query fewer when listing, but `trips` would read a table owned by `access`.

## Consequences

- A trip cannot be handed over to another organizer; that would need a new decision and an invariant for the transfer.
- Whether an email belongs to a user can be probed by an organizer. Acceptable with test identities; a real system would send an invitation instead.
- Listing a user's trips takes two queries (their memberships, then those trips).
- Revoking access takes effect on the person's next request, because every use case checks membership in its own transaction.
