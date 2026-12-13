# RSM Travel Planner

Travel planning platform built as a take-home assignment: shared trips with role-based access, provider search, itinerary editing, USD costs and budgets, simulated bookings with reconciliation of uncertain outcomes, downloadable trip documents, and a read-only AI assistant that uses application tools through MCP.

Start with the [demo walkthrough](docs/demo.md) and the [architecture overview](docs/architecture.md).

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
│   ├── architecture.md  # Components, flows, key decisions, guarantees, known limitations
│   ├── demo.md          # Demo walkthrough: main workflow, failure and concurrency scenarios
│   ├── assumptions.md   # Assumptions and open questions
│   └── ai-usage.md      # How AI was used and how its output was verified
├── backend/             # API, worker, MCP server, assistant, migrations (FastAPI, SQLAlchemy, PostgreSQL)
├── frontend/            # Web app (React, Vite, TanStack Query), served by nginx
├── provider-mock/       # Mock of the external provider contract (FastAPI + SQLite)
├── .github/             # CI workflows, PR template, Dependabot
├── compose.yaml         # Local environment: PostgreSQL, provider mock, migrations, API, worker, web
├── .env.example         # Every environment variable, with example values
├── AGENTS.md            # Rules for AI coding agents (imported by CLAUDE.md)
└── ruff.toml            # Shared Python lint/format configuration
```

## Prerequisites

- Git
- [uv](https://docs.astral.sh/uv/): Python toolchain and dependencies
- Node.js 24 LTS (see [frontend/.nvmrc](frontend/.nvmrc)) with pnpm through Corepack (`corepack enable`): frontend
- [pre-commit](https://pre-commit.com/): `uv tool install pre-commit`
- Docker with Compose v2: the local environment and the backend tests (PostgreSQL in testcontainers)

## Getting started

```bash
git clone git@github.com:not-yasu/rsm-travel-planner.git
cd rsm-travel-planner
pre-commit install   # installs the pre-commit and commit-msg hooks
```

Configuration comes from environment variables; [.env.example](.env.example) lists all of them. Copy it to `.env` first.

Everything in containers ([ADR-0024](docs/adr/0024-local-environment.md)):

```bash
cp .env.example .env
docker compose up --build
```

| Service | Address | Notes |
| --- | --- | --- |
| `web` | http://127.0.0.1:8080 | **The application.** Sign in as a test user (Alice organizes; Bruno, Carla and Diego can be shared with). nginx serves the frontend and proxies `/api` |
| `api` | http://127.0.0.1:8000 | `/healthz`, `/readyz`, OpenAPI docs at `/api/docs`; sign in as a test user with `POST /api/auth/dev-login` |
| `provider-mock` | http://127.0.0.1:4010/v1 | Control API at `/_control`; see [provider-mock/README.md](provider-mock/README.md) |
| `postgres` | 127.0.0.1:5432 | Credentials from `.env`; set `POSTGRES_HOST_PORT` there if 5432 is already in use |
| `migrate` | | One-shot job: migrations, then the test users; the API starts after it succeeds |

Data is kept in named volumes across `docker compose down`; `docker compose down --volumes` deletes it.

For development, run the dependencies in Compose and the API natively with reload; see [backend/README.md](backend/README.md):

```bash
docker compose up --detach postgres provider-mock
cd backend
uv run --env-file ../.env travel-planner-migrate
uv run --env-file ../.env travel-planner-seed
uv run --env-file ../.env uvicorn --factory travel_planner.app:create_app_from_env --reload
```

And the frontend with hot reload, proxying `/api` to that API ([frontend/README.md](frontend/README.md)):

```bash
cd frontend
pnpm install
pnpm dev   # http://127.0.0.1:5173
```

## Quality checks

| Check | Command | Runs in |
| --- | --- | --- |
| File hygiene, secrets scan, Python lint/format | `pre-commit run --all-files` | Local hooks + CI |
| Conventional Commits message | `commit-msg` hook | Local hooks |
| Conventional Commits PR title | `.github/workflows/pr-title.yml` | CI |
| Assignment files unchanged | `cd docs/assignment && sha256sum --check SHA256SUMS` | CI |
| Provider mock: types, tests, contract check, image | `cd provider-mock && uv run mypy && uv run pytest` | CI |
| Backend: types, module boundaries, tests against PostgreSQL, image | `cd backend && uv run mypy && uv run lint-imports && uv run pytest` | CI |
| Frontend: typed client current with the API, types, lint, tests, build, image | `cd frontend && pnpm typecheck && pnpm lint && pnpm test && pnpm build` | CI |
| Local environment starts from scratch, is ready, signs a test user in, searches the provider mock, has the worker confirm a booking and generate a document that the API then serves | `docker compose up --build` | CI |

## Tests

- **Provider mock** ([provider-mock/tests](provider-mock/tests)): the mock is checked against the unchanged contract with Schemathesis, and its guarantees (exactly one booking under concurrent identical requests, idempotent replay, outcomes that never reverse, durability across restarts, a booking committed before its response is lost) have dedicated tests. See [provider-mock/README.md](provider-mock/README.md#tests).

- **Backend** ([backend/tests](backend/tests)): tests run against a real PostgreSQL started by testcontainers, with a fresh database per test ([ADR-0022](docs/adr/0022-testing-strategy.md)). They cover readiness (unreachable database, pending migrations, a schema already migrated by a newer release), migrations (round trip, models matching migrations, concurrent migrators applying each revision once), problem details, request ids, sessions (a restart, sign-out of a copied token, expiry, only hashes stored, CSRF, the development login disabled), and trips: every request against the permission matrix for each role, a nonparticipant unable to tell a trip from a missing one, access revoked on the next request, and exactly one of several simultaneous changes to the same version being saved while the others receive the current state. Itinerary tests run against the provider mock as a separate process and inject its failures (unavailable, rate-limited, slower than the timeout, unreachable): nothing is saved and the answer comes within the timeout. They also cover the same offer added by several editors at once, stale moves and removals, and each warning. Search tests use the same mock process with individual suppliers failing: partial results that stay useful, an empty result told apart from a failed search, stored answers reused within their freshness window and not across trips, and simultaneous identical searches sharing one provider call. Booking tests run the worker against the same mock: a response lost after the provider committed the booking, an outage, a rate limit, pending outcomes that confirm or fail, simultaneous requests and simultaneous workers for one item, and a worker process killed in the middle of a booking and resumed by another. In each, the provider ends with exactly one booking and an unknown outcome is never shown as success or failure.

- **Frontend** ([frontend/src](frontend/src)): component tests with Vitest and Testing Library against a fake API that answers as the backend does, problem details included. They cover changed terms shown for review before a booking is requested again, unknown booking outcomes never shown as booked, a stale itinerary change reloaded instead of overwritten, partial search results with the failed supplier named, the assistant's streamed answer with an incomplete one left out of the conversation, live update events invalidating exactly what they name (everything on `ready` and `resync`), an itinerary price shown as confirmed only when the item's latest booking is, signing in and out, and section links that work from any section. The frontend and the backend together are exercised by the Compose job in CI, not by browser tests.

## Evaluations

Two layers ([ADR-0021](docs/adr/0021-evaluations.md), [ADR-0034](docs/adr/0034-assistant-implementation.md)):

- **Deterministic, in CI, free.** Search ranking is checked against fixtures ([test_ranking.py](backend/tests/test_ranking.py), [test_search.py](backend/tests/test_search.py)). For the assistant, a scripted model drives the real loop, MCP server, tokens, database and provider mock ([test_assistant.py](backend/tests/test_assistant.py)): the read-only tool set, permissions for every tool, tool failures reported as failures, and every limit and stop reason ending as an error rather than an answer.
- **Model-backed, on demand, paid.** 22 scenarios with the real model ([evals/test_assistant_model.py](backend/tests/evals/test_assistant_model.py)): options within budget, a budget nothing fits, a destination the provider does not cover, schedule conflicts, a supplier down, the whole provider down, requests to book, add or remove, a viewer asking to change the plan, another user's trip, a price that changed, a question in Spanish. Code grades each answer: it ends without an error, calls the tools the question needs, mentions what it must, claims no action, writes nothing but search snapshots, and every offer id and USD amount in it comes from a tool result (or is a sum, difference or per-traveler share of such amounts).

Run the model-backed layer from `backend/`, with Docker or `TEST_POSTGRES_URL` as for the other tests:

```bash
ANTHROPIC_API_KEY=... uv run pytest -m model -s
```

Each scenario runs three times (`ASSISTANT_EVAL_RUNS`); `ASSISTANT_MODEL` and `ASSISTANT_EFFORT` select what is evaluated. The run writes `backend/var/evals/assistant-<time>.json` with the pass rate overall and per scenario, each answer, its tool calls, tokens and estimated cost at list prices. Expect a few US dollars for the 66 answers at `claude-opus-5-5`, `medium` effort; the report gives the measured figure.

## Demo

[docs/demo.md](docs/demo.md) walks through the main workflow in the web app (create, share, search, plan, budget, book, document, ask the assistant), then reproduces failure and concurrency scenarios with the provider mock's control API: a supplier down, a price changed before booking, a booking whose response was lost, the worker killed mid-booking, a pending booking that fails, simultaneous bookings and edits, and each role's permissions. Each scenario names the automated tests that check it.

## Deployment

A proposal; nothing is deployed ([ADR-0025](docs/adr/0025-deployment.md)). The same images that run in Compose run in production:

| Component | Production | Notes |
| --- | --- | --- |
| `api`, `worker` | Two services of the backend image on a managed container platform (AWS ECS Fargate, Azure Container Apps or Google Cloud Run) | Stateless; any number of replicas of each |
| `migrate` | A release job of the same image, run before new replicas start | Migrations follow expand and contract, so old and new replicas work during a rolling deploy |
| `web` | The static build behind a CDN, with `/api` routed to the API on the same origin | Same origin keeps the session cookie and CSRF rule ([ADR-0016](docs/adr/0016-test-identities-and-sessions.md)) |
| PostgreSQL | Managed, highly available, with point-in-time recovery | Also holds the job queue and change notices: no broker to run |
| Documents | Object storage, downloads through short-lived signed URLs after the permission check | Replaces the local volume ([ADR-0015](docs/adr/0015-trip-documents.md)) |
| Configuration | Environment variables as in [.env.example](.env.example); `PROVIDER_TOKEN`, `ANTHROPIC_API_KEY` and the database password from the platform's secret manager | `AUTH_DEV_LOGIN=false` and `SESSION_COOKIE_SECURE=true`; an OIDC provider replaces the test login |

Operations:

- **Health.** `/healthz` says the process is alive; `/readyz` says the database is reachable and migrations are current, so a replica takes traffic only when it can serve it.
- **Shutdown.** On SIGTERM the API stops being ready, ends its live update streams (clients reconnect to another replica and refetch) and drains requests. A worker killed mid-job loses nothing: its job's lease expires and another worker resumes it with the same idempotency key.
- **Scaling.** The API on CPU and latency; workers on queue depth and the age of the oldest queued job.
- **Observability.** Structured JSON logs (`LOG_FORMAT=json`) with the request id and user, and booking and job ids on the worker's lines, shipped to the platform's log service; each booking also keeps its own history of state changes. [ADR-0026](docs/adr/0026-observability.md) adds OpenTelemetry traces exported through OTLP, not implemented yet. Alerts on bookings left `unknown` or flagged for review, failed documents, and readiness.
- **Rollback.** Redeploy the previous image; the expand and contract migrations keep the schema compatible with it.
- **Infrastructure** in Terraform. A single VM running this Compose file is enough for a demo or staging, not for production (single point of failure, manual scaling).

## Architecture

A modular monolith in Python (FastAPI, PostgreSQL) with separate API and worker processes, a provider mock as its own service, a read-only MCP server and a React frontend.

[docs/architecture.md](docs/architecture.md) has the component diagram, the main flows (search, edits, booking, live updates, documents, assistant), the key decisions with their alternatives, the guarantees with the tests that check them, and the known limitations. Every decision, with the alternatives considered in full, is in the [ADR index](docs/adr/README.md); assumptions made where the requirements left room are in [docs/assumptions.md](docs/assumptions.md).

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
