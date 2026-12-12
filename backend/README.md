# Backend

The travel planner API: FastAPI on PostgreSQL through async SQLAlchemy, with Alembic migrations ([ADR-0002](../docs/adr/0002-modular-monolith.md), [ADR-0003](../docs/adr/0003-fastapi.md), [ADR-0005](../docs/adr/0005-sqlalchemy-and-alembic.md)). One image runs every backend process; the worker joins it with the job queue ([ADR-0006](../docs/adr/0006-postgres-job-queue.md)).

## Running it

The whole environment runs with `docker compose up --build` from the repository root. For development, run PostgreSQL and the provider mock in Compose and the API natively with reload:

```bash
cp ../.env.example ../.env                         # once
docker compose up --detach postgres provider-mock  # from the repository root
uv sync
uv run --env-file ../.env travel-planner-migrate
uv run --env-file ../.env travel-planner-seed
uv run --env-file ../.env uvicorn --factory travel_planner.app:create_app_from_env --reload
```

| Command | Purpose |
| --- | --- |
| `travel-planner-api` | API server (the image's default command). |
| `travel-planner-migrate` | Applies pending migrations and exits. |
| `travel-planner-seed` | Creates or updates the test users and exits. Refuses to run unless `AUTH_DEV_LOGIN` is enabled. |

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATABASE_URL` | required | `postgresql+asyncpg://user:password@host:5432/database` (percent-encode reserved characters in the password). |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |
| `LOG_FORMAT` | `json` | `json` (one object per line) or `console` (readable, for development). |
| `API_HOST`, `API_PORT` | `127.0.0.1`, `8000` | Listening address (the image uses `0.0.0.0`). |
| `AUTH_DEV_LOGIN` | `false` | Enables the passwordless development login and `travel-planner-seed`. |
| `SESSION_TTL_HOURS` | `168` | Hours a session lasts after signing in. |
| `SESSION_COOKIE_SECURE` | `true` | Sends the session cookie over HTTPS only; `false` only for local development over HTTP. |

## Operational behavior

- **Health.** `GET /healthz` answers while the process is alive and never touches the database. `GET /readyz` is 200 only when the database answers within 3 seconds and its schema is at a revision this code knows; otherwise it is 503 with the failing check ([ADR-0025](../docs/adr/0025-deployment.md)). A schema already migrated by a newer release counts as ready, because migrations follow expand/contract: the previous release keeps serving during a rolling deploy.
- **Migrations** never run on API startup. `travel-planner-migrate` runs them as a separate step (the `migrate` service in Compose, a release job in production) and takes a PostgreSQL advisory lock, so concurrent migrators apply each revision once.
- **Errors** are [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem details (`application/problem+json`) with `type`, `title`, `status`, `detail`, `instance` and `request_id`, plus a stable `code` where a client needs to tell errors apart; validation errors add an `errors` list. Unexpected errors are logged with their traceback and returned as a generic 500 ([ADR-0007](../docs/adr/0007-rest-api.md)).
- **Logs** are JSON lines from structlog, including those of uvicorn and SQLAlchemy. Every line written while handling a request carries its `request_id`, which is also returned in the `X-Request-Id` header, and the `user_id` once the session is resolved. A caller's own `X-Request-Id` is kept when it is 1 to 64 characters of `A-Z a-z 0-9 . _ -` ([ADR-0026](../docs/adr/0026-observability.md)).

## Signing in

There is no identity system: the application has four test users and a development login ([ADR-0016](../docs/adr/0016-test-identities-and-sessions.md), [ADR-0027](../docs/adr/0027-session-storage-and-test-users.md)). Trip roles are granted per trip, so no test user is an organizer, editor or viewer by itself.

| Request | Result |
| --- | --- |
| `GET /api/auth/dev-users` | The test users: `alice`, `bruno`, `carla` and `diego` `@example.test`. |
| `POST /api/auth/dev-login` with `{"email": "alice@example.test"}` | Starts a session and sets the `tp_session` cookie. 401 for an unknown email. |
| `GET /api/me` | The signed-in user, or 401 (`not_authenticated`). |
| `POST /api/auth/logout` | Ends the session and clears the cookie. |

```bash
curl --cookie-jar cookies.txt --header 'Content-Type: application/json' --header 'X-Requested-With: curl' \
  --data '{"email": "alice@example.test"}' http://127.0.0.1:8000/api/auth/dev-login
curl --cookie cookies.txt http://127.0.0.1:8000/api/me
```

- **Sessions** live in PostgreSQL, so they survive an API restart and can be revoked at once. The cookie is `HttpOnly` and `SameSite=Lax` and holds a random 256-bit token; the database stores only its SHA-256. A session lasts `SESSION_TTL_HOURS` from sign-in, judged by the database clock.
- **CSRF.** Every `POST`, `PUT`, `PATCH` and `DELETE` under `/api` must send the `X-Requested-With` header (any value), or it is rejected with 403 (`csrf_header_required`).
- **Disabled by default.** Without `AUTH_DEV_LOGIN=true` the two `dev-` endpoints answer 404 and the seed command refuses to run.

## Migrations

Revisions live in [src/travel_planner/migrations/versions](src/travel_planner/migrations/versions) and are numbered. Every ORM model module is imported in [models.py](src/travel_planner/models.py), so autogenerate sees it:

```bash
uv run --env-file ../.env alembic revision --autogenerate --rev-id 0003 -m "add trips"
```

Review the generated file before committing: autogenerate misses renames and data migrations. A test compares the models with the migrated schema, so a model change without its migration fails CI.

## Tests

```bash
uv run pytest   # needs Docker: PostgreSQL runs in testcontainers
uv run mypy
```

Each test that needs a database gets a new, empty one in a shared PostgreSQL container ([ADR-0022](../docs/adr/0022-testing-strategy.md)). Without Docker, set `TEST_POSTGRES_URL` to the `postgresql+asyncpg://` URL of an existing server, as a user allowed to create databases.

- `test_health.py`: liveness without a database; readiness with an unreachable database, before migrations, when current, and after a newer release migrated the schema.
- `test_migrations.py`: upgrade, downgrade and upgrade again; models match the migrations; four `travel-planner-migrate` processes started at once all succeed and leave one version row.
- `test_errors.py`: problem details for 404, 405 (with `Allow`), 422 and application errors; a 500 that logs the traceback without disclosing it; request id propagation and JSON request logs.
- `test_access.py`: sign-in and the current user; a session that survives an API restart, ends at sign-out even for a copied token, and expires; only the token's hash is stored; cookie attributes; the CSRF header; the development login disabled; the seed command run twice and refused where the login is off.
- `test_config.py`: settings from the environment, validation of `DATABASE_URL`, secrets kept out of `repr`.
