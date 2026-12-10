# ADR-0002: Modular monolith with API and worker processes

- Status: Accepted
- Date: 2026-12-10

## Context

The product combines request/response operations (trips, itinerary, search), long-running or uncertain work (booking submission and reconciliation, document generation) and a read-only assistant. Several guarantees span modules in a single step: a booking intent must be recorded together with the job that executes it, and a document request together with its generation job.

The candidate guide treats a modular monolith and microservices as equally valid and states that more processes or layers earn no extra credit.

## Decision

- One Python codebase organised as modules: `access` (identity, membership, authorization), `trips` (trip and itinerary), `search`, `bookings`, `documents`, `assistant` (MCP server and agent loop) and `jobs` (queue infrastructure).
- Modules interact through their service interfaces, never through each other's tables or ORM models. The boundaries are enforced in CI with import-linter contracts.
- Two processes built from the same image: `api` (HTTP, SSE and MCP) and `worker` (background jobs, ADR-0006).
- The provider mock is a separate service because it stands in for an external system (ADR-0011).

## Alternatives considered

- **Single process with in-process background tasks.** Simplest to run, but work in progress is lost on every restart or deploy, and CPU-heavy document rendering competes with request handling.
- **Microservices.** Independent deployment and scaling, but steps that are one local transaction here (intent plus job, document plus job) would become distributed workflows with an outbox or sagas, adding failure modes and infrastructure without a requirement that needs them.

## Consequences

- Cross-module invariants rely on local ACID transactions.
- The API and the worker scale independently.
- Module boundaries depend on the import-linter contracts staying green.
- A module whose load or release cadence diverges (document rendering, the assistant) can be extracted behind its existing interface.
