# ADR-0027: Hashed session tokens, fixed expiry and a seed command for test users

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0016 chose seeded test users and server-side sessions in PostgreSQL behind a cookie. Implementing it left three points open: what the `sessions` table stores, when a session ends, and how the test users reach the database. US-02 depends on these sessions for every permission check, and the cross-cutting requirements ask that saved state survives restarts.

## Decision

- **Only a hash is stored.** The cookie carries a random 256-bit token; `sessions` stores its SHA-256 and nothing else. A fast hash is appropriate because the token is random, not a password.
- **Fixed lifetime.** A session ends `SESSION_TTL_HOURS` after sign-in (default 168) or at sign-out, whichever comes first. Expiry is compared against the database clock, so every API replica agrees. Validating a session is one indexed read and no write.
- **Signing in cleans up.** It ends the session the browser already had and deletes the user's expired sessions, so no separate cleanup job is needed yet.
- **Test users come from a command.** `travel-planner-seed` upserts them by email, keeping their ids across runs, and refuses to run unless `AUTH_DEV_LOGIN` is enabled. The development login endpoints answer 404 unless it is enabled, and it is off by default.
- **CSRF header.** State-changing requests under `/api` must send `X-Requested-With`; this is checked once, on the router every module mounts under.

## Alternatives considered

- **Storing the token itself.** Simpler to inspect, but anyone able to read the table (a backup, a log, a read-only injection) could act as any signed-in user.
- **Sliding expiry.** No active user is signed out, but every request writes (or needs throttling logic), and a stolen token can be kept alive indefinitely.
- **Absolute and idle timeouts together.** The usual recommendation for a production identity system; more moving parts than a development login justifies.
- **Seeding in a migration.** No extra step, but test data would become part of the schema history and reach production.
- **Creating the user on first sign-in.** No seed at all, but a person could not be added to a trip before signing in once.

## Consequences

- A leaked `sessions` table does not allow session takeover, and a session cannot be recovered from the database: support can revoke one, not reuse it.
- An active user signs in again when the lifetime ends.
- Expired sessions of a user who never returns stay until a cleanup job exists; the worker (ADR-0006) is the place for it.
- The local environment runs one more step after migrating; production never gets test users.
