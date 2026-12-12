# ADR-0034: The assistant's MCP tokens, read-only connections and event stream

- Status: Accepted
- Date: 2026-12-12

## Context

ADR-0018 to ADR-0021 decided an MCP server mounted in the API, an assistant loop in the backend that uses it as an MCP client, Claude Opus 5.5 as the model and two layers of evaluation. Building them (US-11, US-12) left open how the loop reaches `/mcp`, how its token is signed, how the database refuses writes from the tools, what the response stream contains and where a conversation lives. Two points change ADR-0018: its third read-only layer (a dedicated database role) and its import-linter layer, which cannot tell a module's read functions from its write functions.

## Decision

**Reaching the MCP server.** The assistant's MCP client speaks streamable HTTP to the API's own `/mcp/` route through an in-process ASGI transport (`httpx2.ASGITransport`). Every call goes through the real route, the bearer-token check and the full protocol, without a socket, a port or a URL to configure. The server is stateless with JSON responses, so any API process answers any call.

**Tokens.** For each answer the API issues an HMAC-SHA256 token naming the user, with audience `mcp`, valid for the answer's timeout plus a minute. The MCP SDK's bearer middleware verifies it (`TokenVerifier`), and every tool loads the user it names. The signing key is random per process: the process that issues a token is the one that verifies it, so there is no secret to configure, store, rotate or leak. Nothing outside the process can obtain a token, so external MCP clients are not supported (US-12 does not require them).

**Read-only, in three layers** (replacing ADR-0018's list):

1. The server registers six read tools; a test compares the tool list the model receives with `TOOL_NAMES`, and a tool the model invents (`add_item`) comes back as an error result.
2. Every tool except `search_offers` reads through a second connection pool whose sessions start with `default_transaction_read_only=on`: PostgreSQL itself rejects any write made through it. `search_offers` calls the search use case, whose only write is the provider-answer snapshot (ADR-0013). Import-linter also keeps the assistant out of `travel_planner.jobs`, since bookings and documents start as queued jobs, and away from other modules' internals.
3. Every tool goes through the use cases the REST API uses, with their permission checks: a trip id alone grants nothing.

**The answer stream.** `POST /api/trips/{id}/assistant/messages` checks that the user may use the assistant on the trip (viewer or above), then answers with server-sent events: `text` as it is written, `tool_call` and `tool_result` (`ok`, and the error when it failed) for each call, then exactly one of `done` (tool calls and token usage) or `error` (`code` and `message`). Error codes: `refused`, `incomplete` (output limit), `too_many_steps` (eight rounds of tool calls by default), `timeout` (120 seconds by default for the whole answer), `model_unavailable` and `assistant_failed`. An answer that ends with `error` is incomplete even if text came before it. Without `ANTHROPIC_API_KEY` the endpoint answers 503 `assistant_not_configured`; the rest of the API is unaffected.

**Conversations.** The server stores none. The client sends the earlier turns as text (at most 40, alternating, starting with the user) with each message. A forged turn can only mislead the user who sends it, and every tool still checks that user's permissions.

**The loop.** A manual loop over the Messages API (beta namespace, for the server-side refusal fallback): adaptive thinking with explicit effort (`medium` by default), `tool_choice` left `auto`, tool calls of one turn run concurrently and their results return in one message, failed calls as `is_error` results. The system prompt and tools are cached with one breakpoint; the growing conversation with automatic caching. The loop runs in its own task, so the time limit covers it alone and a client that disconnects cancels it.

## Alternatives considered

- **A dedicated PostgreSQL role (ADR-0018).** It would also limit which tables a tool can read, but creating roles needs `CREATEROLE`, another password and URL, and changes to Compose and CI. A read-only transaction gives the guarantee that matters, no writes, with one connection setting.
- **Forwarding the session cookie to `/mcp`.** No token code, but the cookie is a broad credential that also authorizes writes under `/api`.
- **A configured URL for `/mcp`.** Real network traffic, at the cost of a URL per environment and a shared secret across replicas.
- **An in-memory MCP transport.** Simplest, but `/mcp` would not be an HTTP endpoint and its authentication would go untested.
- **Stored conversations.** Survive reloads and can be audited, but need a table, retention and deletion rules, which the PRD does not ask for.
- **The SDK's tool runner.** Less code, but the loop needs control the runner does not give: the round limit as an error event, per-call events and the stop reasons reported to the user.

## Consequences

- The read-only guarantee for trips, items, bookings and documents holds in the database, whatever a future tool does with the read-only pool.
- A token is only good inside the process that issued it; a restart invalidates tokens in flight, which only affects the answers in progress then.
- Assistant answers hold an HTTP connection for up to the timeout; the cost of each is logged (`assistant.answer`, with token usage).
- The model-backed evaluation (ADR-0021) is `uv run pytest -m model -s` with `ANTHROPIC_API_KEY` set: 22 scenarios, three runs each by default, graded by code, with a JSON report of pass rates, tokens and estimated cost in `backend/var/evals/`.
