# Backend

The travel planner API: FastAPI on PostgreSQL through async SQLAlchemy, with Alembic migrations ([ADR-0002](../docs/adr/0002-modular-monolith.md), [ADR-0003](../docs/adr/0003-fastapi.md), [ADR-0005](../docs/adr/0005-sqlalchemy-and-alembic.md)). One image runs every backend process; the worker joins it with the job queue ([ADR-0006](../docs/adr/0006-postgres-job-queue.md)).

## Running it

The whole environment runs with `docker compose up --build` from the repository root. For development, run PostgreSQL and the provider mock in Compose and the API natively with reload:

```bash
cp ../.env.example ../.env                         # once
docker compose up --detach postgres provider-mock  # from the repository root
uv sync
uv run --env-file ../.env travel-planner-migrate
uv run --env-file ../.env uvicorn --factory travel_planner.app:create_app_from_env --reload
```

| Command | Purpose |
| --- | --- |
| `travel-planner-api` | API server (the image's default command). |
| `travel-planner-migrate` | Applies pending migrations and exits. |

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | required | `postgresql+asyncpg://user:password@host:5432/database` (percent-encode reserved characters in the password). |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `LOG_FORMAT` | `json` | `json` (one object per line) or `console` (readable, for development). |
| `API_HOST`, `API_PORT` | `127.0.0.1`, `8000` | Listening address (the image uses `0.0.0.0`). |

## Operational behavior

- **Health.** `GET /healthz` answers while the process is alive and never touches the database. `GET /readyz` is 200 only when the database answers within 3 seconds and its schema is at a revision this code knows; otherwise it is 503 with the failing check ([ADR-0025](../docs/adr/0025-deployment.md)). A schema already migrated by a newer release counts as ready, because migrations follow expand/contract: the previous release keeps serving during a rolling deploy.
- **Migrations** never run on API startup. `travel-planner-migrate` runs them as a separate step (the `migrate` service in Compose, a release job in production) and takes a PostgreSQL advisory lock, so concurrent migrators apply each revision once.
- **Errors** are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details (`application/problem+json`) with `type`, `title`, `status`, `detail`, `instance` and `request_id`; validation errors add an `errors` list. Unexpected errors are logged with their traceback and returned as a generic 500 ([ADR-0007](../docs/adr/0007-rest-api.md)).
- **Logs** are JSON lines from structlog, including those of uvicorn and SQLAlchemy. Every line written while handling a request carries its `request_id`, which is also returned in the `X-Request-Id` header. A caller's own `X-Request-Id` is kept when it is 1 to 64 characters of `A-Z a-z 0-9 . _ -` ([ADR-0026](../docs/adr/0026-observability.md)).

## Migrations

Revisions live in [src/travel_planner/migrations/versions](src/travel_planner/migrations/versions) and are numbered. Every ORM model module is imported in [models.py](src/travel_planner/models.py), so autogenerate sees it:

```bash
uv run --env-file ../.env alembic revision --autogenerate --rev-id 0002 -m "add trips"
```

Review the generated file before committing: autogenerate misses renames and data migrations. A test compares the models with the migrated schema, so a model change without its migration fails CI.

## Tests

```bash
uv run pytest   # needs Docker: PostgreSQL runs in testcontainers
uv run mypy
```

Each test that needs a database gets a new, empty one in a shared PostgreSQL container ([ADR-0022](../docs/adr/0022-testing-strategy.md)).

- `test_health.py`: liveness without a database; readiness with an unreachable database, before migrations, when current, and after a newer release migrated the schema.
- `test_migrations.py`: upgrade, downgrade and upgrade again; models match the migrations; four `travel-planner-migrate` processes started at once all succeed and leave one version row.
- `test_errors.py`: problem details for 404, 405 (with `Allow`), 422 and application errors; a 500 that logs the traceback without disclosing it; request id propagation and JSON request logs.
- `test_config.py`: settings from the environment, validation of `DATABASE_URL`, secrets kept out of `repr`.
