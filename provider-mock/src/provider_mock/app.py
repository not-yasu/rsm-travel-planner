"""Application factory and entry point."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Awaitable, Callable

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from provider_mock import contract, control
from provider_mock.config import Settings
from provider_mock.service import ProviderError
from provider_mock.store import Store

logger = logging.getLogger("provider_mock")


def _request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", "unknown"))


def _error_response(request: Request, error: ProviderError) -> JSONResponse:
    body: dict[str, object] = {
        "code": error.code,
        "message": error.message,
        "requestId": _request_id(request),
    }
    if error.details:
        body["details"] = error.details
    return JSONResponse(body, status_code=error.status, headers=error.headers)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    # The supplied contract is the API description; FastAPI's generated one would differ.
    app = FastAPI(title="Travel provider mock", openapi_url=None, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.store = Store(settings.database_path)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = f"req-{uuid.uuid4().hex[:16]}"
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-Id"] = request.state.request_id
        logger.info(
            "request_id=%s method=%s path=%s status=%s duration_ms=%.0f",
            request.state.request_id,
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
        )
        return response

    @app.exception_handler(ProviderError)
    async def provider_error(request: Request, error: ProviderError) -> JSONResponse:
        return _error_response(request, error)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        problems = [
            {"location": ".".join(str(part) for part in item["loc"]), "message": item["msg"]}
            for item in error.errors()
        ]
        return _error_response(
            request,
            ProviderError(
                400,
                "BAD_REQUEST",
                "Invalid request parameters or body.",
                details={"errors": problems},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        # Keep the exception's headers: a 405 must list the allowed methods in `Allow`.
        headers = dict(error.headers or {})
        if error.status_code == 404:
            mapped = ProviderError(
                404, "NOT_FOUND", "No resource exists at this path.", headers=headers
            )
        else:
            mapped = ProviderError(
                error.status_code, "BAD_REQUEST", str(error.detail), headers=headers
            )
        return _error_response(request, mapped)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        # The failed transaction was rolled back, so nothing was created: 503 is truthful.
        logger.exception("request_id=%s unexpected error", _request_id(request), exc_info=error)
        return _error_response(
            request,
            ProviderError(
                503,
                "PROVIDER_UNAVAILABLE",
                "The requested provider operation is temporarily unavailable.",
            ),
        )

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(contract.router, prefix="/v1")
    app.include_router(control.router, prefix="/_control")
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        access_log=False,
        timeout_graceful_shutdown=5,
    )
