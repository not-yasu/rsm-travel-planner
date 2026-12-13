# ADR-0036: Frontend runtime, serving, routing and tests

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0023 chose React, Vite, TypeScript and TanStack Query, a client generated from the OpenAPI document, explicit states in every view, and serving from the API's origin. Building it left open the Node version, how the frontend is served next to the API, routing, how tests run, and how the generated client is kept in step with the API.

## Decision

- **Node 24 LTS**, pinned in `.nvmrc` and `engines`, with pnpm through Corepack (`packageManager`). Node 20 is out of support, and current Vite needs a newer one.
- **nginx serves the build in a `web` container** and proxies `/api` to the API with `proxy_buffering off` and a long read timeout, so live updates and assistant answers stream through it. Unknown paths return `index.html`, so client routes survive a reload. Hashed assets are cached for good; the page always revalidates. In development, Vite's proxy does the same.
- **React Router.** Pages are `/` (trips) and `/trips/:id/...` with one route per section (overview and participants, itinerary, search, budget, bookings, documents, assistant), so each can be reloaded and linked.
- **The OpenAPI document is exported by the backend** (`travel-planner-openapi`, no database needed) and committed beside the frontend. CI fails when the export or the generated types differ from what is committed.
- **Tests: Vitest and Testing Library in jsdom**, against a fake `fetch` that answers as the API does, problem details included, and a controllable `EventSource`. The type check, ESLint and the production build also run in CI. The frontend and backend together are checked by the Compose job (the page, a client route and `/api` through nginx), not by browser tests.

## Alternatives considered

- **Staying on Node 20.** Nothing to install, but an unsupported runtime and an older toolchain.
- **FastAPI serving the build.** One container less, but a Node stage in the backend image and static file caching in the API.
- **TanStack Router.** Typed routes, at the cost of more setup for seven routes.
- **Playwright end-to-end tests.** Real browser flows, but slower and more brittle CI for a part the evaluation does not focus on.

## Consequences

- An API change goes with its regenerated client in the same PR, or CI fails.
- Component tests cover the behaviors that matter for correctness: changed terms, stale versions, unknown outcomes, partial results, incomplete answers and event-driven refetching. They do not cover layout or real browsers.
- The production image is static files behind nginx and could be served from a CDN; `/api` must reach the API on the same origin for the cookie and CSRF rules (ADR-0016).
