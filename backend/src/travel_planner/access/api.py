"""HTTP surface of the access module: development sign-in, the current user and CSRF."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Annotated, Any, Literal

import structlog
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from travel_planner.access import service
from travel_planner.access.policy import Action, Role
from travel_planner.access.service import Member, User
from travel_planner.config import Settings
from travel_planner.problems import Problem

SESSION_COOKIE = "tp_session"
CSRF_HEADER = "X-Requested-With"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


async def require_csrf_header(request: Request) -> None:
    """Reject state-changing requests that lack a custom header.

    A form or link on another site cannot add a custom header, and a cross-origin script
    can only add one after a CORS preflight, which succeeds only for the frontend origin.
    Together with ``SameSite=Lax`` on the cookie, another site cannot act as the user.
    """
    if request.method not in _SAFE_METHODS and not request.headers.get(CSRF_HEADER):
        raise Problem(
            403,
            f"State-changing requests must send the {CSRF_HEADER} header.",
            code="csrf_header_required",
        )


async def current_user(request: Request) -> User:
    token = request.cookies.get(SESSION_COOKIE)
    user = await service.authenticate(request.app.state.sessions, token) if token else None
    if user is None:
        raise Problem(401, "Sign in to continue.", code="not_authenticated")
    # Every later log line of this request, including the request log, names the user.
    structlog.contextvars.bind_contextvars(user_id=str(user.id))
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def still_allowed(request: Request, trip_id: uuid.UUID, action: Action) -> bool:
    """Whether the request's session is still valid and still allows the action.

    For requests that outlive a moment, such as a live update stream: the session may be
    signed out or expire, and the user may be removed from the trip, while it is open.
    """
    token = request.cookies.get(SESSION_COOKIE)
    sessions = request.app.state.sessions
    user = await service.authenticate(sessions, token) if token else None
    if user is None:
        return False
    async with sessions() as session:
        try:
            await service.authorize(session, user, trip_id, action)
        except Problem:
            return False
    return True


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def require_dev_login(request: Request) -> None:
    if not _settings(request).auth_dev_login:
        # Where the development login is off, it does not exist.
        raise Problem(404)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str


class DevLogin(BaseModel):
    email: str = Field(min_length=1, max_length=320, examples=["alice@example.test"])


router = APIRouter(tags=["access"])
type _Responses = dict[int | str, dict[str, Any]]
_unauthenticated: _Responses = {401: {"description": "No valid session."}}
_dev_only: _Responses = {404: {"description": "The development login is disabled."}}


@router.get(
    "/auth/dev-users",
    response_model=list[UserOut],
    dependencies=[Depends(require_dev_login)],
    responses=_dev_only,
)
async def dev_users(request: Request) -> list[User]:
    """The test identities a developer can sign in as."""
    return await service.list_users(request.app.state.sessions)


@router.post(
    "/auth/dev-login",
    response_model=UserOut,
    dependencies=[Depends(require_dev_login)],
    responses={401: {"description": "No test user has that email."}, **_dev_only},
)
async def dev_login(body: DevLogin, request: Request, response: Response) -> User:
    """Sign in as a test user, without a password. Not an identity system (ADR-0016)."""
    settings = _settings(request)
    ttl = timedelta(hours=settings.session_ttl_hours)
    result = await service.log_in(
        request.app.state.sessions,
        body.email,
        ttl=ttl,
        replacing=request.cookies.get(SESSION_COOKIE),
    )
    if result is None:
        raise Problem(401, "No test user has that email.", code="unknown_test_user")
    user, token = result
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(ttl.total_seconds()),
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
    )
    return user


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response) -> None:
    """End the current session, if any, and clear the cookie."""
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await service.log_out(request.app.state.sessions, token)
    response.delete_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_settings(request).session_cookie_secure,
    )


@router.get("/me", response_model=UserOut, responses=_unauthenticated)
async def me(user: CurrentUser) -> User:
    return user


class MemberIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=1, max_length=320, examples=["bruno@example.test"])
    # The organizer is the creator of the trip and is never granted (ADR-0028).
    role: Literal[Role.VIEWER, Role.EDITOR]


class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user: UserOut
    role: Role


_trip_errors: _Responses = {
    **_unauthenticated,
    403: {"description": "Your role on the trip does not allow this."},
    404: {"description": "No such trip, or you are not a participant."},
}


@router.get(
    "/trips/{trip_id}/members",
    response_model=list[MemberOut],
    responses={**_unauthenticated, 404: _trip_errors[404]},
)
async def members(trip_id: uuid.UUID, user: CurrentUser, request: Request) -> list[Member]:
    """Everyone with access to the trip. Any participant can see the list."""
    return await service.list_members(request.app.state.sessions, user, trip_id)


@router.post(
    "/trips/{trip_id}/members",
    response_model=MemberOut,
    responses={
        **_trip_errors,
        409: {"description": "The organizer cannot be changed."},
        422: {"description": "Invalid request, or no user has that email."},
    },
)
async def set_member(
    trip_id: uuid.UUID, body: MemberIn, user: CurrentUser, request: Request
) -> Member:
    """Give a user view or edit access, or change it. Repeating the request is harmless."""
    return await service.set_member(
        request.app.state.sessions, user, trip_id, body.email, Role(body.role)
    )


@router.delete(
    "/trips/{trip_id}/members/{user_id}",
    status_code=204,
    responses={**_trip_errors, 409: {"description": "The organizer cannot be removed."}},
)
async def remove_member(
    trip_id: uuid.UUID, user_id: uuid.UUID, user: CurrentUser, request: Request
) -> None:
    """Take a participant's access away, effective on their next request."""
    await service.remove_member(request.app.state.sessions, user, trip_id, user_id)
