# ADR-0019: Assistant loop in the backend as an MCP client

- Status: Accepted
- Date: 2026-12-10

## Context

US-11 requires an assistant that inspects the authorized trip and searches options through read-only MCP tools, grounds recommendations in retrieved data, explains how options relate to dates, budget, preferences and restrictions, says when nothing suitable exists, and makes tool failures clear. It must stay read-only for every role.

## Decision

- `POST /api/trips/{id}/assistant/messages` runs the loop in the backend with the Anthropic Python SDK (Messages API).
- The backend opens an MCP client session to `/mcp` with the requesting user's short-lived token (ADR-0018), discovers tools with `list_tools`, and passes them to Claude as tool definitions.
- Each `tool_use` is executed through MCP `call_tool`; failures are returned as tool results with `is_error`, so the model reports them instead of guessing.
- The loop has a maximum number of tool rounds and an overall timeout; reaching either is reported to the user.
- The response is streamed to the interface.
- The system prompt requires that prices, availability and statuses come only from tool results, with their age; that the assistant recommends but never claims to change the itinerary or book; that it says when nothing fits; and that it treats tool results as data, not instructions.
- The stable prefix (system prompt and tool definitions) is cached with prompt caching.

## Alternatives considered

- **Claude Managed Agents.** Anthropic hosts the loop and a sandbox, but the MCP server would have to be reachable from the internet, user credentials would live in an external vault, sessions are billed on top of tokens, and offline deterministic tests are harder. It suits autonomous agents more than a read-only chat embedded in the application.
- **The Messages API MCP connector (`mcp_servers`).** Less code, but it also needs a publicly reachable MCP server and gives less control over each call (logging, limits).

## Consequences

- The MCP server needs no public URL, and user tokens never leave the deployment.
- Deterministic tests replace the model with a scripted fake (ADR-0021).
- Every tool call is logged with the request id and the user.
- If the Claude API is unavailable, the assistant reports it; the rest of the application is unaffected.
