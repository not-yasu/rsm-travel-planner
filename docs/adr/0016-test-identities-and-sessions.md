# ADR-0016: Test identities with cookie sessions

- Status: Accepted
- Date: 2026-12-10

## Context

The candidate guide accepts test identities and does not require a custom identity system. Live updates use `EventSource` (ADR-0008), which cannot send custom headers. The assistant's MCP calls must act with the requesting user's permissions (ADR-0018).

## Decision

- Seeded test users. A development login (`POST /api/auth/dev-login`) selects one and creates a server-side session in PostgreSQL (random 256-bit id, user, expiry).
- The session id travels in a cookie with `HttpOnly`, `SameSite=Lax` and, outside local development, `Secure`.
- CSRF protection: `SameSite=Lax`, a required custom header on state-changing requests, and CORS limited to the frontend origin.
- Trip roles live in `trip_members (trip_id, user_id, role)` with `organizer`, `editor` and `viewer`.

## Alternatives considered

- **JWT bearer tokens in the `Authorization` header.** Standard for APIs, but SSE would need a polyfill or a token in the URL (which leaks into logs), the token is readable by scripts, and revocation before expiry is hard.
- **An OIDC provider in Docker Compose (for example Keycloak).** Realistic, but substantial setup that the guide does not require.

## Consequences

- SSE works without workarounds, and scripts cannot read the session.
- Sessions can be revoked immediately.
- The development login is not a production identity system; production replaces it with an OIDC provider while sessions and authorization stay unchanged.
