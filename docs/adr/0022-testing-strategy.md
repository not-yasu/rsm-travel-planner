# ADR-0022: Testing against real infrastructure with injected failures

- Status: Accepted
- Date: 2026-12-10

## Context

The candidate guide asks for automated evidence for the product requirements, with "checks that can detect real failures rather than only verify prepared mock responses", and states that a coverage percentage is not the goal.

## Decision

- Backend tests use pytest against a **real PostgreSQL** (testcontainers), isolated per test.
- Integration tests call the provider mock over HTTP and inject failures through its control API (ADR-0011).
- Each claimed guarantee has a test that would fail without it, for example:

| Requirement | Test |
| --- | --- |
| US-06 | Two concurrent updates with the same version: one succeeds, the other gets 412 with the current state |
| US-08 | Concurrent booking requests for one item produce one intent and one provider booking |
| US-08 | The mock commits a booking and drops the response: the intent goes `unknown`, then reconciles to the real outcome |
| US-08 | A worker killed mid-job: another worker resumes it and no confirmed booking is lost |
| US-07 | A price change before booking leads to `needs_confirmation`, never to a booked state |
| US-09, US-10 | An interrupted generation is never `ready`; a checksum mismatch is detected |
| US-02, US-12 | Permission matrix across REST, SSE, downloads and MCP tools |
| US-03 | One supplier failing yields partial results with a warning |
| US-05 | Property-based tests (Hypothesis): splits sum to the total; sums are exact |
| Restarts | Data is still present after services restart |
| Contract | Schemathesis checks the mock against `openAPI.json` |

- Pure logic (money, schedule overlaps) also has fast unit tests.
- The frontend has one or two Playwright end-to-end tests of the main workflow.

## Alternatives considered

- **SQLite in tests.** Fast, but different locking, no `SKIP LOCKED` and different numeric behavior: tests could pass while production fails.
- **Unit tests with mocked repositories and HTTP clients.** Fast and isolated, but they verify calls to the mocks, not that duplicates, races and partial failures are handled.

## Consequences

- Tests take seconds rather than milliseconds and need Docker, which GitHub-hosted runners provide.
- Concurrency tests assert invariants (exactly one booking, no lost version) rather than timing.
