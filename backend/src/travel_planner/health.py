"""Liveness and readiness probes (ADR-0025).

``/healthz`` only says the process answers. ``/readyz`` says it can serve traffic: the
database is reachable and its schema is at the revision this code expects, so a replica
running new code never takes requests against an unmigrated schema.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from travel_planner import migrations
from travel_planner.problems import Problem

READINESS_TIMEOUT_SECONDS = 3

router = APIRouter(tags=["health"])


async def readiness_checks(
    engine: AsyncEngine, expected: migrations.ExpectedSchema
) -> dict[str, str]:
    try:
        async with asyncio.timeout(READINESS_TIMEOUT_SECONDS), engine.connect() as connection:
            current = await connection.run_sync(migrations.current_revisions)
    except (OSError, SQLAlchemyError, TimeoutError):
        return {"database": "unreachable", "migrations": "unknown"}
    return {"database": "ok", "migrations": expected.status(current)}


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz", responses={503: {"description": "Not ready; see checks."}})
async def readyz(request: Request) -> dict[str, Any]:
    checks = await readiness_checks(request.app.state.engine, request.app.state.expected_schema)
    if checks["database"] != "ok" or checks["migrations"] == "pending":
        raise Problem(503, "The service is not ready to serve requests.", extra={"checks": checks})
    return {"status": "ready", "checks": checks}
