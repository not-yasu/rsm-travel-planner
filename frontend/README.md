# Frontend

The web application: React, Vite, TanStack Query and React Router, in TypeScript ([ADR-0023](../docs/adr/0023-frontend.md), [ADR-0036](../docs/adr/0036-frontend-implementation.md)). Visual polish is not the goal; every view says what state it is in.

## Running it

Node 24 LTS ([.nvmrc](.nvmrc)) with pnpm through Corepack:

```bash
corepack enable
pnpm install
pnpm dev        # http://127.0.0.1:5173, proxying /api to http://127.0.0.1:8000 (API_URL overrides it)
```

In Compose, the `web` service builds it and serves it with nginx on http://127.0.0.1:8080, proxying `/api` to the API ([nginx.conf](nginx.conf)), so the session cookie and the event streams work on one origin.

## How it talks to the API

- **A typed client** ([src/api/client.ts](src/api/client.ts)) generated from the backend's OpenAPI document ([src/api/openapi.json](src/api/openapi.json) → [src/api/schema.d.ts](src/api/schema.d.ts) with `pnpm run api`). An API change that is not regenerated fails CI, and a mismatch fails the type check.
- **Errors are problem details.** Views branch on `code` (`version_conflict`, `terms_changed`, …), never on wording.
- **Server state lives in TanStack Query.** Retries for network errors and 5xx only; writes are never retried automatically. Refetch on window focus and reconnection.
- **Live updates** ([src/live.ts](src/live.ts)). One `EventSource` per open trip. Each event invalidates the queries it names; `ready` (every connect and reconnect) and `resync` invalidate the whole trip. The page shows whether it is live or reconnecting.
- **Optimistic concurrency.** Moves, removals and trip edits send `If-Match` with the version shown. On 412 nothing is overwritten: the current version is shown or reloaded.
- **Bookings.** The request carries the revision and price on screen. On `terms_changed` the new terms are shown, and nothing is requested until the user reviews and confirms them. Unknown or pending outcomes are labelled as such, with what happens next.
- **The assistant.** Answers stream from a `fetch` (EventSource cannot POST) and show each tool call. The conversation is kept in the page and sent as history; an answer that ended with an error is marked incomplete and left out.

## Tests

```bash
pnpm typecheck
pnpm lint
pnpm test
```

Component tests ([src/**/*.test.tsx](src)) run in jsdom against a fake API ([src/test/server.tsx](src/test/server.tsx)) that answers with JSON or problem details and records each request, plus a controllable `EventSource`.
