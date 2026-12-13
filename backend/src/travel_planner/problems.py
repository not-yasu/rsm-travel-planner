"""Errors as RFC 9457 problem details (ADR-0007).

Every error response is ``application/problem+json`` with ``type``, ``title``, ``status``,
optional ``detail``, a stable ``code`` where clients branch on the error, the ``instance``
path and the ``request_id`` for diagnostics. Unexpected
errors become a 500 in the request middleware (observability.py), which logs the details and
never returns them.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_JSON = "application/problem+json"


# Named after RFC 9457 problem details, which is what it renders as.
class Problem(Exception):  # noqa: N818
    """An error the client can act on, rendered as problem details."""

    def __init__(
        self,
        status: int,
        detail: str | None = None,
        *,
        code: str | None = None,
        title: str | None = None,
        type_: str = "about:blank",
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(detail or title or HTTPStatus(status).phrase)
        self.status = status
        self.detail = detail
        # Stable and machine-readable: clients branch on it, never on the wording of detail.
        self.code = code
        # With the default type, the title must be the status phrase (RFC 9457, 4.2.1).
        self.title = title or HTTPStatus(status).phrase
        self.type = type_
        self.extra = extra or {}
        self.headers = headers


def render(problem: Problem, *, instance: str, request_id: str | None) -> JSONResponse:
    body: dict[str, Any] = {"type": problem.type, "title": problem.title, "status": problem.status}
    if problem.detail:
        body["detail"] = problem.detail
    if problem.code:
        body["code"] = problem.code
    body["instance"] = instance
    body["request_id"] = request_id
    body |= problem.extra
    return JSONResponse(
        body, status_code=problem.status, media_type=PROBLEM_JSON, headers=problem.headers
    )


def problem_response(request: Request, problem: Problem) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    return render(problem, instance=request.url.path, request_id=request_id)


UNEXPECTED = Problem(500, "Something went wrong. Quote the request_id when reporting it.")


def install_problem_handlers(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    async def handle_problem(request: Request, problem: Problem) -> JSONResponse:
        return problem_response(request, problem)

    @app.exception_handler(RequestValidationError)
    async def handle_invalid_request(
        request: Request, error: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {"location": list(item["loc"]), "message": item["msg"], "type": item["type"]}
            for item in error.errors()
        ]
        return problem_response(
            request,
            Problem(
                422,
                "The request is invalid; see errors for each field.",
                extra={"errors": errors},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
        phrase = HTTPStatus(error.status_code).phrase
        detail = None if error.detail == phrase else str(error.detail)
        headers = dict(error.headers) if error.headers else None
        return problem_response(request, Problem(error.status_code, detail, headers=headers))
