# ADR-0006: Job queue in PostgreSQL

- Status: Accepted
- Date: 2026-12-10

## Context

Booking submission, retries and reconciliation (ADR-0010) and document generation (ADR-0015) are long-running or uncertain. They must survive crashes, restarts and deploys, and their statuses must reflect actual outcomes. A job must never be lost between the moment the user's action is recorded and the moment the work is scheduled.

## Decision

A `jobs` table in the application database:

- A job is inserted **in the same transaction** as the change that triggers it.
- Workers claim one job atomically: `UPDATE … WHERE id = (SELECT id … FOR UPDATE SKIP LOCKED LIMIT 1)`, setting `status = running`, a `lease_until` deadline and an incremented `attempts`.
- A running worker extends its lease periodically. A job whose lease expired is claimable again, so work held by a dead worker resumes elsewhere.
- Failures are retried with exponential backoff and jitter, honouring the provider's `Retry-After`. After the last attempt the job is `failed`, with its last error, and visible to users where it affects them.
- Workers wake up on `LISTEN/NOTIFY` with a short polling fallback.
- Concurrency is limited per job kind, so a burst of document rendering cannot delay booking reconciliation.
- Delivery is **at-least-once**: every handler is idempotent (idempotency keys for bookings, deterministic rendering and atomic writes for documents).

## Alternatives considered

- **Procrastinate.** A maintained PostgreSQL queue with the same transactional benefit, but less direct control over lease and retry semantics, which matter for booking reconciliation.
- **Celery with Redis.** Mature and high-throughput, but writing to PostgreSQL and publishing to Redis is a dual write that needs an outbox anyway, and it adds two components.
- **In-process tasks.** Lost on every restart; they cannot provide recoverable long-running operations.

## Consequences

- No Redis or broker to run.
- Queue traffic shares the database; finished jobs are purged on a schedule.
- If sustained throughput outgrows the database, jobs move to a dedicated broker fed by a transactional outbox, keeping the same handler contracts.
