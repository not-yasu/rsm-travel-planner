# Agent instructions

Rules and workflow for AI coding agents (Claude Code, Codex, Cursor, …) working in this repository. They apply equally to humans; this is the short version of the project's conventions. `CLAUDE.md` imports this file.

## Project

Take-home assignment: a travel planning platform with shared trips, provider search, itinerary editing, USD costs and budgets, simulated bookings, downloadable trip documents, and a read-only AI assistant that uses application tools through MCP. The evaluation focuses on backend engineering.

Requirements are the source of truth. Read the relevant parts before non-trivial work:

- `docs/assignment/candidate-guide.md`: constraints, deliverables, evaluation criteria.
- `docs/assignment/prd.md`: user stories (`US-xx`) and acceptance criteria.
- `docs/assignment/openAPI.json`: external provider contract, mocked and consumed over HTTP.

Decisions live in `docs/adr/`. Assumptions and open questions live in `docs/assumptions.md`.

## Hard rules

- Never modify anything in `docs/assignment/`. Files are byte-for-byte as supplied; CI verifies their SHA-256 checksums.
- The application talks to the provider only through its public HTTP contract: never through the mock's data store, internals or control endpoints.
- The assistant and its MCP tools are read-only. No tool may modify an itinerary or request a booking, and every tool enforces the acting user's trip permissions (a trip ID alone grants nothing).
- Money is USD only: decimal strings on the wire, `Decimal` in Python (never `float`), rounding rules defined and documented in one place.
- Never present estimates, search offers or unknown outcomes as confirmed.
- Datetimes are timezone-aware. Price validity and expiry depend on it.
- No secrets in code or commits. Configuration comes from the environment, and `.env.example` documents every variable.

## Stack

- Backend, provider mock, MCP layer: Python managed with uv; FastAPI, SQLAlchemy 2.0 and Alembic on PostgreSQL; ruff (lint and format), mypy (types), pytest (tests).
- Frontend: TypeScript, React, Vite and TanStack Query, managed with pnpm.
- Architecture: see the [ADR index](docs/adr/README.md). Read the ADR covering an area before changing it; a change that contradicts an ADR needs a new ADR that supersedes it.

Component commands (run from the component's directory):

| Component | Install | Check |
| --- | --- | --- |
| `backend/` | `uv sync` | `uv run mypy && uv run lint-imports && uv run pytest` (needs Docker for PostgreSQL) |
| `provider-mock/` | `uv sync` | `uv run mypy && uv run pytest` |
| `frontend/` | `pnpm install` (Node 24) | `pnpm typecheck && pnpm lint && pnpm test` |

After changing the API, regenerate the frontend's client: `uv run travel-planner-openapi > ../frontend/src/api/openapi.json` in `backend/`, then `pnpm run api` in `frontend/`. CI fails when either is out of date.

Each component documents itself in its own README. Component commands are added here as each component is scaffolded.

## Workflow

- Two long-lived branches: `develop` (integration, the default branch) and `main` (released versions only). Never commit to either directly; a pre-commit hook blocks it.
- Branch from `develop` as `<type>/<short-description>` (`feat/trip-sharing`, `fix/booking-retry`) and open the PR against `develop`.
- Commits and PR titles follow [Conventional Commits](https://www.conventionalcommits.org/): `feat(backend): add trip creation endpoint`. PRs into `develop` are squash-merged, so the PR title becomes the commit.
- Releases are promoted from `develop` to `main` by a PR titled `chore(release): vX.Y.Z`, merged with a merge commit (never squash, so both branches keep a shared history), then tagged. See the README's release section.
- Reference user stories in PRs (`US-08`) when a change implements or tests one.
- Before pushing, `pre-commit run --all-files` and the affected test suites must pass.
- A behavior change ships with a test that fails without it. Prefer tests that exercise real failure modes (timeouts, duplicate requests, concurrent edits, restarts) over tests that only replay canned mock responses.
- Record significant design decisions as ADRs in `docs/adr/` (start from `docs/adr/template.md`).
- Record ambiguous requirements in `docs/assumptions.md` instead of resolving them silently.
- Keep it simple: more processes, layers or folders earn no credit (candidate guide, "What we will evaluate").
