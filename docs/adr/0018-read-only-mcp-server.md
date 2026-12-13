# ADR-0018: Read-only MCP server mounted in the API

- Status: Accepted; the token signing and the read-only layers are refined by [ADR-0034](0034-assistant-implementation.md)
- Date: 2026-12-10

## Context

US-12 requires read-only application capabilities exposed through MCP (option search and trip information), discovered and invoked by the built-in assistant, tied to the acting user's permissions, and with no itinerary modification or booking actions. The SDK, transport and deployment are open.

## Decision

- An MCP server built with the official Python SDK, mounted at `/mcp` in the FastAPI application, using the streamable HTTP transport.
- Tools, all read-only: `list_my_trips`, `get_trip` (itinerary, costs and warnings), `get_budget`, `search_offers` (through the application's search service, ADR-0013), `get_offer` (current terms) and `get_booking_statuses`.
- Each assistant conversation gets a short-lived token for the requesting user (audience `mcp`, read scope, a few minutes). Every tool authorizes through the same policy as the REST API (ADR-0017).
- Read-only is enforced in three layers:
  1. Only read tools are registered; a test asserts that the discovered tool list equals the allowed set.
  2. The MCP module cannot import write services (import-linter contract).
  3. Tool handlers use a database role with `SELECT` on application tables and `INSERT` only on search snapshots, so a write to trips, items or bookings fails in the database itself.

## Alternatives considered

- **A separate MCP service calling the REST API with the user's delegated token.** Strongest isolation and independent scaling, at the cost of another service, another network hop and token forwarding. It is the extraction path if assistant load grows.
- **stdio transport.** Simple locally, but one process per conversation does not fit containers or concurrent users.

## Consequences

- One deployment shares authentication and read services with the API.
- Any MCP client could connect using a valid user token.
- The search tool's only write, the snapshot cache, is not user data and is limited by the database role.
