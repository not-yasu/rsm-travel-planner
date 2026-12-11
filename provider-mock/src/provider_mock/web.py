"""FastAPI dependencies shared by the contract and control routers."""

from __future__ import annotations

import hashlib
import hmac
from typing import Annotated, cast

from fastapi import Depends, Request

from provider_mock.config import Settings
from provider_mock.service import ProviderError
from provider_mock.store import Store


def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def get_store(request: Request) -> Store:
    return cast(Store, request.app.state.store)


def _matches(candidate: str, expected: str) -> bool:
    return hmac.compare_digest(candidate.encode(), expected.encode())


def require_caller(request: Request) -> str:
    """Authenticate the bearer token and return an opaque id for the caller it represents.

    Bookings, references and idempotency keys are scoped to this id. It is a hash, so tokens
    are never stored.
    """
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    known = get_settings(request).tokens
    if scheme.lower() != "bearer" or not any(_matches(token, valid) for valid in known):
        raise ProviderError(
            401,
            "UNAUTHORIZED",
            "The provider token is missing or invalid.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def require_control(request: Request) -> None:
    expected = get_settings(request).control_token
    if expected is None:
        raise ProviderError(404, "NOT_FOUND", "The control API is disabled.")
    if not _matches(request.headers.get("X-Control-Token", ""), expected):
        raise ProviderError(401, "UNAUTHORIZED", "The control token is missing or invalid.")


SettingsDep = Annotated[Settings, Depends(get_settings)]
StoreDep = Annotated[Store, Depends(get_store)]
Caller = Annotated[str, Depends(require_caller)]
