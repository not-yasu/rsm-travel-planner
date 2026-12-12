"""Settings, read only from environment variables (documented in .env.example)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True)

    # postgresql+asyncpg://user:password@host:5432/database
    database_url: SecretStr
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    # The external travel provider (docs/assignment/openAPI.json). The API process
    # requires the token; migrations and the seed command do not use the provider.
    provider_base_url: str = "http://127.0.0.1:4010/v1"
    provider_token: SecretStr | None = None
    provider_timeout_seconds: float = Field(default=5, gt=0)
    # How long a stored search answers the same query for the same trip (ADR-0013).
    search_ttl_seconds: int = Field(default=60, ge=0)
    # Passwordless sign-in as a seeded test user (ADR-0016). Off unless enabled explicitly.
    auth_dev_login: bool = False
    session_ttl_hours: int = Field(default=168, gt=0)
    # Only local development over plain HTTP turns this off.
    session_cookie_secure: bool = True

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg:// scheme")
        return value
