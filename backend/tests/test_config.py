"""Settings come from the environment and are validated at startup."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from travel_planner.app import create_app_from_env
from travel_planner.config import Settings


def test_settings_are_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:pw@db:5432/app")
    monkeypatch.setenv("LOG_FORMAT", "console")

    settings = Settings()

    assert settings.database_url.get_secret_value() == "postgresql+asyncpg://app:pw@db:5432/app"
    assert settings.log_format == "console"
    assert "pw" not in repr(settings)


def test_database_url_must_use_the_async_driver(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://app:pw@db:5432/app")

    with pytest.raises(ValidationError, match="postgresql\\+asyncpg"):
        Settings()


def test_an_empty_anthropic_key_means_no_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:pw@db:5432/app")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    assert Settings().anthropic_api_key is None


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValidationError, match="database_url"):
        Settings()


def test_development_factory_reads_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:pw@db:5432/app")
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("PROVIDER_TOKEN", "a-provider-token")

    app = create_app_from_env()

    assert app.title == "RSM Travel Planner API"
    assert "a-provider-token" not in repr(app.state.settings)


def test_the_api_refuses_to_start_without_a_provider_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://app:pw@db:5432/app")
    monkeypatch.delenv("PROVIDER_TOKEN", raising=False)

    with pytest.raises(SystemExit, match="PROVIDER_TOKEN is required"):
        create_app_from_env()
