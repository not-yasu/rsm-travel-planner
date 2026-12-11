# ADR-0014: Search relevance with filters and an explainable score

- Status: Accepted
- Date: 2026-12-10

## Context

The evaluation looks for relevant results and grounded recommendations, and states that sophisticated search techniques earn no extra credit. Offers change revisions frequently, and the fixture catalogue is small.

## Decision

1. Search parameters are derived from the trip (destinations, dates, travelers) and can be adjusted by the user.
2. Results are filtered by fit: available, inside the date window, matching the party size.
3. Remaining results are ordered by a simple, visible score: fits the remaining budget, price, and no conflict with the current itinerary.
4. Each result states why it is listed (for example "fits the remaining budget: $320 of $500; no schedule conflict").
5. The assistant receives the same candidates and may reorder them by preferences expressed in natural language, explaining how each relates to dates, budget and restrictions. It never recommends anything outside the retrieved candidates (ADR-0019).

## Alternatives considered

- **Semantic search with embeddings (pgvector).** Handles free-text preferences, but needs an embedding model, an index kept in sync with changing revisions, and its own evaluation; with a small catalogue the language model already covers the semantic part.
- **Provider order.** No logic, but ignores the budget and the itinerary.

## Consequences

- Ranking is deterministic and pinned by fixture-based tests (ADR-0021).
- Natural-language understanding happens only over real candidates, which keeps recommendations grounded.
- With a large or text-heavy catalogue, hybrid retrieval would be evaluated against a labelled query set before adoption.
