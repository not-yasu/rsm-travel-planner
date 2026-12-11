# syntax=docker/dockerfile:1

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
RUN useradd --system --uid 10001 --no-create-home mock && mkdir /data && chown mock /data
COPY --from=build --chown=mock /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PROVIDER_MOCK_HOST=0.0.0.0 \
    PROVIDER_MOCK_PORT=4010 \
    PROVIDER_MOCK_DATABASE_PATH=/data/provider-mock.sqlite3
USER mock
# Bookings, references and idempotency records live here and survive restarts.
VOLUME ["/data"]
EXPOSE 4010
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:4010/healthz', timeout=2)"]
CMD ["provider-mock"]
