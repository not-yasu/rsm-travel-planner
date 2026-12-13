# ADR-0023: Frontend with React, Vite and TanStack Query

- Status: Accepted; runtime, serving, routing and tests are decided in [ADR-0036](0036-frontend-implementation.md)
- Date: 2026-12-10

## Context

The frontend must let users complete the required workflows and understand their outcomes; visual polish is not evaluated. Most of its state is server state that changes through other users' actions and background work, and it must recover after disconnections (ADR-0008).

## Decision

- React with Vite and TypeScript, managed with pnpm.
- TanStack Query for server state: caching, retries, refetch on window focus and network reconnect, and query invalidation driven by live-update events.
- A typed API client generated from the backend's OpenAPI document (`openapi-typescript`); an API change that is not regenerated fails the frontend build.
- Every view shows explicit states: loading, complete, partial, empty, failed, conflict, saved or not saved.
- Plain CSS, keeping effort on behavior.
- Served from the same origin as the API (`/api`), so the session cookie is same-site and no CORS is needed in production.

## Alternatives considered

- **React with hand-written fetch and effects.** Fewer dependencies, but caching, retries, invalidation and race handling by hand invite stale-state bugs.
- **Next.js.** Server rendering and routing included, but it adds a Node server and splits authentication across two servers, with no benefit for an authenticated single-page application.

## Consequences

- The production build is static and can be served from a CDN.
- A global client store is unnecessary; local UI state stays in components.
