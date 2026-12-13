# Architecture decision records

Each record states the context, the decision, the alternatives considered and the consequences. New records start from [template.md](template.md); a decision that changes is superseded by a new record rather than edited in place.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-languages-and-tooling.md) | Languages and tooling | Accepted |
| [0002](0002-modular-monolith.md) | Modular monolith with API and worker processes | Accepted |
| [0003](0003-fastapi.md) | FastAPI as the web framework | Accepted |
| [0004](0004-postgresql.md) | PostgreSQL as the application database | Accepted |
| [0005](0005-sqlalchemy-and-alembic.md) | SQLAlchemy 2.0 and Alembic for data access and migrations | Accepted |
| [0006](0006-postgres-job-queue.md) | Job queue in PostgreSQL | Accepted |
| [0007](0007-rest-api.md) | REST API with OpenAPI and problem details | Accepted |
| [0008](0008-sse-live-updates.md) | Live updates with Server-Sent Events and refetch | Accepted |
| [0009](0009-optimistic-concurrency.md) | Optimistic concurrency per resource | Accepted |
| [0010](0010-booking-intents.md) | Booking intents executed by the worker | Accepted |
| [0011](0011-provider-mock.md) | Provider mock as a separate FastAPI service | Accepted |
| [0012](0012-money-and-rounding.md) | Money representation and rounding | Accepted |
| [0013](0013-search-snapshots.md) | Search snapshots and freshness | Accepted |
| [0014](0014-search-relevance.md) | Search relevance with filters and an explainable score | Accepted |
| [0015](0015-trip-documents.md) | Trip documents rendered as PDF from immutable snapshots | Accepted |
| [0016](0016-test-identities-and-sessions.md) | Test identities with cookie sessions | Accepted |
| [0017](0017-authorization.md) | Central authorization policy | Accepted |
| [0018](0018-read-only-mcp-server.md) | Read-only MCP server mounted in the API | Accepted |
| [0019](0019-assistant-loop.md) | Assistant loop in the backend as an MCP client | Accepted |
| [0020](0020-assistant-model.md) | Claude Opus 5.5 as the assistant model | Accepted |
| [0021](0021-evaluations.md) | Search and assistant evaluations | Accepted |
| [0022](0022-testing-strategy.md) | Testing against real infrastructure with injected failures | Accepted |
| [0023](0023-frontend.md) | Frontend with React, Vite and TanStack Query | Accepted |
| [0024](0024-local-environment.md) | Local environment with Docker Compose | Accepted |
| [0025](0025-deployment.md) | Deployment on managed container services | Accepted |
| [0026](0026-observability.md) | Observability with structured logs, persisted correlation ids and OpenTelemetry | Accepted |
| [0027](0027-session-storage-and-test-users.md) | Hashed session tokens, fixed expiry and a seed command for test users | Accepted |
| [0028](0028-trip-record-and-membership.md) | Trip record, a single organizer and sharing by email | Accepted |
| [0029](0029-itinerary-items.md) | Itinerary items as provider offers with quoted terms | Accepted |
| [0030](0030-search-execution-and-reuse.md) | Search runs in the request, per trip, with shared calls | Accepted |
| [0031](0031-booking-flow-and-worker.md) | Booking requests, the worker's steps and held items | Accepted |
| [0032](0032-budget-view.md) | The budget view and accepted terms on the item | Accepted |
| [0033](0033-document-generation.md) | Document requests, rendering and repair | Accepted |
| [0034](0034-assistant-implementation.md) | The assistant's MCP tokens, read-only connections and event stream | Accepted |
| [0035](0035-live-update-delivery.md) | Live update notices from triggers, rechecked streams and resync | Accepted |
| [0036](0036-frontend-implementation.md) | Frontend runtime, serving, routing and tests | Accepted |
