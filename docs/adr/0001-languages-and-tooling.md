# ADR-0001: Languages and tooling

- Status: Accepted
- Date: 2026-12-08

## Context

The candidate guide requires a Python or TypeScript backend and MCP for the assistant's read-only tools; everything else is open. The evaluation focuses on backend engineering: persistence and integrity, money calculations, concurrency and background work, provider integration and failure handling. Frontend polish is not evaluated, but the frontend must support every required workflow.

## Decision

- Backend, provider mock and MCP layer in **Python**, with uv for environments and dependencies, ruff for linting and formatting, mypy for type checking and pytest for tests.
- Frontend in **TypeScript** with React and Vite, managed with pnpm.
- Repository-wide checks run through pre-commit, locally and in CI.

## Alternatives considered

- **TypeScript end to end** (pnpm workspaces, Node backend). One toolchain and source-shared types between frontend and backend. Not chosen: Python offers exact decimal arithmetic in the standard library, mature transactional persistence and schema migration tooling, and an official MCP SDK, which map directly onto the evaluated areas. Shared types remain achievable by generating TypeScript types from the backend's OpenAPI schema.

## Consequences

- Two toolchains (uv and pnpm) to set up and document.
- The frontend/backend contract is the backend's OpenAPI schema; frontend types are generated from it rather than shared by source.
- Web framework, database, migrations, background processing and MCP transport get their own ADRs.
