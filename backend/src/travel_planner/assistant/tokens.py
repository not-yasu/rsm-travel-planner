"""Short-lived tokens that let the assistant call the MCP server as one user (ADR-0034).

The process that issues a token is the only one that verifies it: the assistant reaches
``/mcp`` inside its own process. The signing key is therefore random per process and never
configured, stored or shared. A token names the user, is good only for the MCP server and
expires after a few minutes; it grants nothing the user could not already do.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
import uuid

AUDIENCE = "mcp"
_VERSION = "v1"


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Tokens:
    def __init__(self, *, ttl_seconds: int) -> None:
        self._key = secrets.token_bytes(32)
        self._ttl = ttl_seconds

    def _sign(self, payload: str) -> str:
        mac = hmac.new(self._key, f"{_VERSION}.{payload}".encode("ascii"), hashlib.sha256)
        return _encode(mac.digest())

    def issue(self, user_id: uuid.UUID, *, now: float | None = None) -> str:
        issued = int(time.time() if now is None else now)
        claims = {"sub": str(user_id), "aud": AUDIENCE, "exp": issued + self._ttl}
        payload = _encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        return f"{_VERSION}.{payload}.{self._sign(payload)}"

    def verify(self, token: str, *, now: float | None = None) -> uuid.UUID | None:
        """The user the token was issued to, or ``None`` if it is not one of ours or expired."""
        version, _, rest = token.partition(".")
        payload, _, signature = rest.partition(".")
        if version != _VERSION or not hmac.compare_digest(signature, self._sign(payload)):
            return None
        try:
            claims = json.loads(_decode(payload))
            subject = uuid.UUID(claims["sub"])
            expires = int(claims["exp"])
            audience = claims["aud"]
        except (binascii.Error, ValueError, KeyError, TypeError):
            return None
        if audience != AUDIENCE or expires <= (time.time() if now is None else now):
            return None
        return subject
