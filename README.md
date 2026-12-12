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
├── provider-mock/       # Mock of the external provider contract (FastAPI + SQLite)
├── .github/             # CI workflows, PR template, Dependabot
├── .env.example         # Every environment variable, with example values
├── AGENTS.md            # Rules for AI coding agents (imported by CLAUDE.md)
└── ruff.toml            # Shared Python lint/format configuration
```

## Prerequisites

- Git
- [uv](https://docs.astral.sh/uv/): Python toolchain and dependencies
- Node.js 20+ and [pnpm](https://pnpm.io/): frontend
- [pre-commit](https://pre-commit.com/): `uv tool install pre-commit`
- Docker: container images and, later, the full local environment

## Getting started

```bash
git clone git@github.com:not-yasu/rsm-travel-planner.git
cd rsm-travel-planner
pre-commit install   # installs the pre-commit and commit-msg hooks
```

Configuration comes from environment variables; [.env.example](.env.example) lists all of them. Copy it to `.env` to run locally.

The provider mock runs on its own; see [provider-mock/README.md](provider-mock/README.md) for its fixture catalogue and the control API used to reproduce failure scenarios:

```bash
cp .env.example .env
cd provider-mock
uv run --env-file ../.env provider-mock   # http://127.0.0.1:4010/v1
```

_TBD: running the application and its dependencies._

## Quality checks

| Check | Command | Runs in |
| --- | --- | --- |
| File hygiene, secrets scan, Python lint/format | `pre-commit run --all-files` | Local hooks + CI |
| Conventional Commits message | `commit-msg` hook | Local hooks |
| Conventional Commits PR title | `.github/workflows/pr-title.yml` | CI |
| Assignment files unchanged | `cd docs/assignment && sha256sum --check SHA256SUMS` | CI |
| Provider mock: types, tests, contract check, image | `cd provider-mock && uv run mypy && uv run pytest` | CI |

## Tests

- **Provider mock** ([provider-mock/tests](provider-mock/tests)): the mock is checked against the unchanged contract with Schemathesis, and its guarantees (exactly one booking under concurrent identical requests, idempotent replay, outcomes that never reverse, durability across restarts, a booking committed before its response is lost) have dedicated tests. See [provider-mock/README.md](provider-mock/README.md#tests).

_TBD: application suites, priorities, coverage and limitations._

## Evaluations

_TBD: search and assistant evaluations; deterministic checks vs. model-backed runs, with their setup and cost._

## Deployment

_TBD: proposed deployment approach._

## Architecture

A modular monolith in Python (FastAPI, PostgreSQL) with separate API and worker processes, a provider mock as its own service, a read-only MCP server and a React frontend. Every decision, with the alternatives considered, is in the [ADR index](docs/adr/README.md).

_TBD: architecture overview, guarantees and known limitations._

## Development workflow

| Branch | Purpose | Receives |
| --- | --- | --- |
| `develop` (default) | Integration of finished work | Squash-merged PRs from `<type>/<short-description>` branches |
| `main` | Released versions only; every commit is tagged `vX.Y.Z` | Merge-commit promotions from `develop` (and hotfixes) |

- Branch from `develop` as `<type>/<short-description>` and open the PR against `develop`. Direct commits to `develop` and `main` are blocked by a local hook.
- Commit messages and PR titles follow [Conventional Commits](https://www.conventionalcommits.org/); the squash commit takes the PR title.
- PRs need green CI.
- Assumptions and open questions go in [docs/assumptions.md](docs/assumptions.md).

### Releases

Versions follow [Semantic Versioning](https://semver.org/), staying on `0.y.z` until the submitted version.

1. Open a PR from `develop` to `main` titled `chore(release): vX.Y.Z`, summarizing what changed since the previous release.
2. Merge it with **Create a merge commit**, never squash, so `main` and `develop` keep a shared history and later promotions stay clean.
3. Tag and publish the release:

   ```bash
   gh release create vX.Y.Z --target main --generate-notes
   ```

A hotfix branches from `main`, is squash-merged into `main` and released as a patch version; then `main` is merged back into `develop` with a PR titled `chore: merge main into develop`, using a merge commit.

## AI usage

AI-assisted development is documented in [docs/ai-usage.md](docs/ai-usage.md). The committed harness starts at [AGENTS.md](AGENTS.md).
