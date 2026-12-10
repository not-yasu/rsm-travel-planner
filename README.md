# RSM Travel Planner

Travel planning platform built as a take-home assignment: shared trips with role-based access, provider search, itinerary editing, USD costs and budgets, simulated bookings with reconciliation of uncertain outcomes, downloadable trip documents, and a read-only AI assistant that uses application tools through MCP.

> **Status:** work in progress. Sections marked _TBD_ are filled in as components land.

## Assignment

- [Candidate guide](docs/assignment/candidate-guide.md)
- [Product requirements (PRD)](docs/assignment/prd.md)
- [External provider contract (OpenAPI)](docs/assignment/openAPI.json), kept unchanged; CI verifies its checksum.

## Repository layout

```text
.
├── docs/
│   ├── assignment/      # Supplied materials, unchanged (+ SHA256SUMS)
│   ├── adr/             # Architecture decision records
│   ├── assumptions.md   # Assumptions and open questions
│   └── ai-usage.md      # How AI was used and how its output was verified
├── .github/             # CI workflows, PR template, Dependabot
├── AGENTS.md            # Rules for AI coding agents (imported by CLAUDE.md)
└── ruff.toml            # Shared Python lint/format configuration
```

## Prerequisites

- Git
- [uv](https://docs.astral.sh/uv/): Python toolchain and dependencies
- Node.js 20+ and [pnpm](https://pnpm.io/): frontend
- [pre-commit](https://pre-commit.com/): `uv tool install pre-commit`
- Docker: _TBD (local dependencies)_

## Getting started

```bash
git clone git@github.com:not-yasu/rsm-travel-planner.git
cd rsm-travel-planner
pre-commit install   # installs the pre-commit and commit-msg hooks
```

_TBD: running the application, the provider mock and their dependencies; example configuration._

## Quality checks

| Check | Command | Runs in |
| --- | --- | --- |
| File hygiene, secrets scan, Python lint/format | `pre-commit run --all-files` | Local hooks + CI |
| Conventional Commits message | `commit-msg` hook | Local hooks |
| Conventional Commits PR title | `.github/workflows/pr-title.yml` | CI |
| Assignment files unchanged | `cd docs/assignment && sha256sum --check SHA256SUMS` | CI |

## Tests

_TBD: suites, priorities, coverage and limitations._

## Evaluations

_TBD: search and assistant evaluations; deterministic checks vs. model-backed runs, with their setup and cost._

## Deployment

_TBD: proposed deployment approach._

## Architecture

A modular monolith in Python (FastAPI, PostgreSQL) with separate API and worker processes, a provider mock as its own service, a read-only MCP server and a React frontend. Every decision, with the alternatives considered, is in the [ADR index](docs/adr/README.md).

_TBD: architecture overview, guarantees and known limitations._

## Development workflow

- Branch from `main` as `<type>/<short-description>`; direct commits to `main` are blocked by a local hook.
- Commit messages and PR titles follow [Conventional Commits](https://www.conventionalcommits.org/).
- PRs are squash-merged and need green CI.
- Assumptions and open questions go in [docs/assumptions.md](docs/assumptions.md).

## AI usage

AI-assisted development is documented in [docs/ai-usage.md](docs/ai-usage.md). The committed harness starts at [AGENTS.md](AGENTS.md).
