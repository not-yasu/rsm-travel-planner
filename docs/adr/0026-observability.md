# ADR-0026: Observability with structured logs, persisted correlation ids and OpenTelemetry

- Status: Accepted
- Date: 2026-12-10

## Context

The evaluation asks for "enough diagnostic information to trace a failed operation and its cause". Failures cross boundaries: a user request creates a job, the worker calls the provider, and the outcome arrives later.

## Decision

- JSON logs (structlog) with `request_id`, `user_id`, `trip_id` and, where relevant, `intent_id`, `document_id` and `job_id`.
- The `request_id` is returned in every response and error body, stored in the job payload, and sent on provider calls.
- Diagnostic data is **persisted in the rows**, not only in logs: booking intents keep attempts, last error code, the provider's `requestId` from its error responses and the history in `booking_events` (ADR-0010); jobs keep their last error; documents keep their failure cause.
- OpenTelemetry instruments FastAPI, SQLAlchemy and httpx. The trace context is stored in job payloads so worker spans link to the originating request. Jaeger runs as an optional Compose profile.
- Key metrics: provider latency and errors per supplier, queue depth and age, bookings per status (especially `unknown`), document generation duration, assistant token usage.

## Alternatives considered

- **Structured logs only.** Simpler, but no per-span latency breakdown, and correlating API and worker activity is manual.
- **A full Grafana stack in Compose** (Prometheus, Loki, Tempo). Production-like dashboards, but several more containers for little additional evidence.

## Consequences

- A failed booking or document can be diagnosed from its row, then followed through logs and traces by request id.
- Production exports through OTLP to any vendor without code changes, with tail-based sampling that keeps all error traces.
