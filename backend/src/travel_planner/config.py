"""Settings, read only from environment variables (documented in .env.example)."""

from __future__ import annotations

from pathlib import Path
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
    # Bookings whose outcome is not known are retried with the same idempotency key:
    # first after the base delay, doubling up to the maximum, for as many days as
    # the provider is known to keep keys (ADR-0010).
    booking_retry_base_seconds: float = Field(default=5, gt=0)
    booking_retry_max_seconds: float = Field(default=300, gt=0)
    booking_reconcile_days: int = Field(default=7, gt=0)
    # How often an idle worker looks for due jobs.
    worker_poll_seconds: float = Field(default=1, gt=0)
    # Where document files are stored: a directory shared by the API and the worker.
    documents_dir: Path = Path("var/documents")
    # Attempts to store a document's file before it is reported as failed.
    document_max_tries: int = Field(default=5, gt=0)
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
