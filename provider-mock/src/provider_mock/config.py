"""Runtime configuration, read from environment variables (documented in .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_DATABASE_PATH = Path("data/provider-mock.sqlite3")


def _tokens(raw: str) -> frozenset[str]:
    return frozenset(token.strip() for token in raw.split(",") if token.strip())


@dataclass(frozen=True)
class Settings:
    database_path: Path = DEFAULT_DATABASE_PATH
    # Bearer tokens accepted on the public contract. Each token is a separate caller.
    tokens: frozenset[str] = field(default_factory=lambda: frozenset({"travel-demo-token"}))
    # Token for the /_control API; the control API is disabled when unset.
    control_token: str | None = None
    quote_ttl_seconds: int = 900
    host: str = "127.0.0.1"
    port: int = 4010

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        return cls(
            database_path=Path(env.get("PROVIDER_MOCK_DATABASE_PATH", str(DEFAULT_DATABASE_PATH))),
            tokens=_tokens(env.get("PROVIDER_MOCK_TOKENS", "travel-demo-token")),
            control_token=env.get("PROVIDER_MOCK_CONTROL_TOKEN") or None,
            quote_ttl_seconds=int(env.get("PROVIDER_MOCK_QUOTE_TTL_SECONDS", "900")),
            host=env.get("PROVIDER_MOCK_HOST", "127.0.0.1"),
            port=int(env.get("PROVIDER_MOCK_PORT", "4010")),
        )
