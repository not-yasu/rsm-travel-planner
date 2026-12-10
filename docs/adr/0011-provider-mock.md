# ADR-0011: Provider mock as a separate FastAPI service

- Status: Accepted
- Date: 2026-12-10

## Context

The candidate guide asks for a mock of the supplied OpenAPI contract, integrated over HTTP, demonstrating price validity, booking idempotency, errors and reconciliation, with reproducible failure scenarios. The application must consume it only through its public contract, and the contract must stay unchanged.

## Decision

- A separate FastAPI service implementing `docs/assignment/openAPI.json`, with its own SQLite database (WAL mode) on a volume, so accepted bookings, references and idempotency records survive restarts.
- Fixtures cover all three categories with at least two logical suppliers each, using future dates or a controllable clock. Fixture locations are documented.
- Booking visibility and idempotency keys are scoped to the caller's bearer token, as the contract specifies.
- A control API outside the contract (`/_control`, with its own token) injects scenarios: a supplier failing, slowing down or rate-limiting; a price change (new revision); the timing and result of pending bookings; committing a booking and then dropping the response; advancing the clock; resetting fixtures.
- The application knows only the provider base URL and token. It never calls `/_control` and never imports the mock's code (an import-linter contract checks this).
- Schemathesis tests the mock against the unchanged contract.

## Alternatives considered

- **Prism (auto-mock from the OpenAPI document).** No code, but stateless: no idempotency, no persisted bookings and no real reconciliation, so US-08 cannot be demonstrated.
- **WireMock or Mockoon scenarios.** Some state and fault injection, but atomic revision checks and idempotent replay are awkward to express in templates.

## Consequences

- The mock is code to maintain, tested on its own.
- Failure scenarios in tests and in the demo are reproducible through the control API.
- Replacing the mock with a real provider is a configuration change for the application.
