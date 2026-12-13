# ADR-0007: REST API with OpenAPI and problem details

- Status: Accepted
- Date: 2026-12-10

## Context

The evaluation looks for clear frontend/backend contracts and understandable errors. Several guarantees map onto standard HTTP semantics: preconditions for concurrent edits, idempotency for repeated requests, and status codes that distinguish kinds of failure.

## Decision

- Resource-oriented REST under `/api`, described by the OpenAPI document FastAPI generates.
- Conditional requests for versioned resources: `ETag` on reads, `If-Match` on writes; a stale version returns **412**, a missing precondition returns **428** (ADR-0009).
- `Idempotency-Key` on creation requests that must not repeat: booking intents and document generation.
- Errors use **RFC 9457** problem details (`application/problem+json`) with `type`, `title`, `status`, `detail`, a stable `code` and the `request_id`. Conflicts include the current state. Validation errors return 422 with field-level details.

Main resources:

```text
POST /api/auth/dev-login · GET /api/me
GET|POST /api/trips · GET|PATCH /api/trips/{id}
POST|DELETE /api/trips/{id}/members
GET /api/trips/{id}/itinerary
POST /api/trips/{id}/items · PATCH|DELETE /api/trips/{id}/items/{item}
POST /api/trips/{id}/searches · GET /api/searches/{id}
POST /api/trips/{id}/items/{item}/quote
POST /api/trips/{id}/items/{item}/booking-intents · GET /api/trips/{id}/bookings
POST|GET /api/trips/{id}/documents · GET /api/documents/{id}/download
GET /api/trips/{id}/events                (SSE, ADR-0008)
POST /api/trips/{id}/assistant/messages   (streaming, ADR-0019)
/mcp                                      (read-only MCP, ADR-0018)
```

## Alternatives considered

- **GraphQL.** Flexible queries, but preconditions, idempotency and HTTP caching are less standard, and query complexity and N+1 loading need extra controls.
- **RPC-style JSON endpoints.** Simple to write but lose HTTP semantics; tRPC would require a TypeScript backend.

## Consequences

- Frontend types are generated from the OpenAPI document (ADR-0023).
- Composite screens may need several requests, which is acceptable at this scale.
- The style mirrors the provider contract, so both integrations read the same way.
