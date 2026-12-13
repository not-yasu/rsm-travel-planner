# syntax=docker/dockerfile:1

# One image for every backend process: the API (default command) and the migration job
# (travel-planner-migrate). ADR-0002, ADR-0025.

# Build stage: install the locked dependencies and the package into a virtual environment.
FROM python:3.13.18-slim-trixie AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.14 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

# Runtime stage: only the virtual environment, run as an unprivileged user.
FROM python:3.13.18-slim-trixie
# /data/documents holds trip documents; a volume mounted there starts with this owner.
RUN useradd --system --uid 10001 --no-create-home app \
    && mkdir -p /data/documents && chown app /data/documents
COPY --from=build --chown=app /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    API_HOST=0.0.0.0 \
    API_PORT=8000 \
    LOG_FORMAT=json
USER app
EXPOSE 8000
# Liveness only; orchestrators route traffic on /readyz (database reachable, schema current).
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["travel-planner-api"]
