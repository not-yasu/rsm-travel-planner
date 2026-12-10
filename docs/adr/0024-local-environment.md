# ADR-0024: Local environment with Docker Compose

- Status: Accepted
- Date: 2026-12-10

## Context

The evaluation includes reproducible startup, clear dependencies, data retention, readiness and shutdown behavior. Reviewers should be able to run everything without installing language toolchains.

## Decision

- `docker compose up` starts `postgres`, `provider-mock`, `migrate` (a one-shot job that applies migrations and loads sample data), `api`, `worker` and `frontend` (static build with a proxy to `/api`). Jaeger is available as an optional profile (ADR-0026).
- Health checks and `depends_on` conditions (`service_healthy`, `service_completed_successfully`) order startup.
- Named volumes keep application and mock data across restarts and `docker compose down`; only `down -v` removes them.
- `.env.example` documents every variable; configuration comes only from the environment.
- For development, dependencies run in Compose while the API (`uv run`) and the frontend (`pnpm dev`) run natively with hot reload.
- CI starts the same Compose file from scratch and runs a smoke test of the main workflow.

## Alternatives considered

- **Compose for dependencies only.** A faster inner loop, but reviewers would need Python, uv, Node and pnpm, adding setup steps that can fail.
- **Dev containers.** A uniform editor environment, but tied to specific tooling and still requires starting the application.

## Consequences

- The first run builds images and takes longer.
- The same images are used in the proposed production deployment (ADR-0025).
