# ADR-0004: PostgreSQL as the application database

- Status: Accepted
- Date: 2026-12-10

## Context

The evaluation stresses persistence and integrity: data that survives restarts, consistent related records, protection against incomplete writes, exact USD amounts, duplicate prevention and preserved booking and document history. The API runs as several replicas, and background work needs a durable queue (ADR-0006).

## Decision

PostgreSQL is the only application database. The design relies on:

- Transactions for every multi-row change (for example an intent and its job).
- `NUMERIC(12,2)` for money (ADR-0012).
- Unique and partial unique indexes for idempotency and "one active intent per item".
- `SELECT … FOR UPDATE SKIP LOCKED` for the job queue.
- `LISTEN/NOTIFY` to fan out live updates to API replicas (ADR-0008).
- `JSONB` for immutable offer and trip snapshots.
- `timestamptz` for every instant.

The default isolation level (READ COMMITTED) is combined with conditional updates on version columns (ADR-0009) and explicit row locks where a check-then-write is needed. SERIALIZABLE is not used globally.

## Alternatives considered

- **SQLite.** No infrastructure, but a single writer at a time, no `SKIP LOCKED` or `NOTIFY`, and a local file that several replicas cannot share. It is used only inside the provider mock, which runs as one instance (ADR-0011).
- **MongoDB.** Convenient for trip-shaped documents, but memberships, foreign keys and cross-record uniqueness would be enforced by hand, and multi-document transactions are less idiomatic.

## Consequences

- One more container to run locally (ADR-0024).
- Read replicas, if added, serve only lag-tolerant reads; read-after-write paths and version checks always use the primary.
- Scaling path in order: indexes and query plans, connection pooling (PgBouncer), vertical scaling, read replicas, partitioning of high-churn tables.
