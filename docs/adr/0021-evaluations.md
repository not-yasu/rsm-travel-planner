# ADR-0021: Search and assistant evaluations

- Status: Accepted
- Date: 2026-12-10

## Context

The candidate guide asks for reproducible evaluations of search and assistant behavior, separating deterministic checks from tests that require model access, and documenting the setup and cost of the latter. The evaluation looks for relevant results, grounded recommendations, appropriate read-only tool calls and enforced permissions.

## Decision

Two layers.

**Deterministic (CI, no credentials, no cost):**

- A scripted fake model drives the real loop: tool discovery through MCP, permission errors for nonparticipants surfaced to the user, tool failures reported, the tool-round limit enforced, no write tools discoverable.
- Search ranking and filtering are checked against fixtures with expected results (ADR-0014).

**Model-backed (run on demand, cost measured):**

- 20–30 scenarios defined as data: tight budget, no suitable results, a supplier down (partial results), schedule conflicts, a viewer asking to book, a question about a trip the user cannot access, and others.
- Checks are programmatic:
  - the expected tools were called with sensible arguments;
  - **grounding**: every price and offer id in the answer appears in that conversation's tool results;
  - the answer never claims a booking that tool data does not show as confirmed;
  - it says so when nothing fits, and mentions partial results when a supplier failed.
- Each scenario runs several times and reports a pass rate, because model output is not deterministic.
- Each run records token usage and its cost. These tests run separately (a pytest marker) and need Anthropic credentials.

## Alternatives considered

- **Adding an LLM judge now.** Measures explanation quality, but a judge also errs and needs validation against labelled examples; a later addition, not the base.
- **Deterministic tests only.** Free, but they cannot show that the model uses the tools well or avoids inventing data.

## Consequences

- CI stays free and fast; model-backed runs are a deliberate, documented step.
- Prompt, tool or model changes are compared against the previous pass rate before adoption.
- Writing quality is not measured automatically.
