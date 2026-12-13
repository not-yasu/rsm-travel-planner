# ADR-0020: Claude Opus 5.5 as the assistant model

- Status: Accepted
- Date: 2026-12-10

## Context

The assistant must choose the right read-only tools, reason across dates, budget, preferences and restrictions, and never invent prices, availability or bookings (US-11). Volume in this project is low; the costly failure is an ungrounded recommendation, not the token bill.

## Decision

- Model: Claude Opus 5.5 (`claude-opus-5-5`), configured through an environment variable.
- Adaptive thinking, with `effort` set explicitly rather than relying on the default.
- `tool_choice` stays `auto`: this model rejects forced tool choice, and the system prompt states when tools must be used.
- Refusals (`stop_reason: "refusal"`) are handled explicitly, with the API's server-side fallback enabled.

## Alternatives considered

- **Claude Sonnet 5.5** (`claude-sonnet-5-5`). About half the price and strong at tool use; the first candidate if cost matters more.
- **Claude Haiku 5.5** (`claude-haiku-5-5`). Far cheaper and faster, with more risk on recommendations that combine several constraints.

Prices at the time of writing, per million input/output tokens: Opus 5.5 $4/$20, Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50.

## Consequences

- Highest per-token cost of the three; prompt caching of the stable prefix reduces it.
- Changing models is a configuration change, but it is made only after running the evaluation suite (ADR-0021) on the candidate and comparing pass rate and cost per resolved conversation.
- Model-backed evaluations require Anthropic credentials and cost money; their setup and measured cost are documented with the evaluations.
