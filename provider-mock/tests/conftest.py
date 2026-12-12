from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from provider_mock.app import create_app
from provider_mock.config import Settings
from tests.support import CONTROL_TOKEN, NOW, OTHER_TOKEN, TOKEN, control


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_path=tmp_path / "provider-mock.sqlite3",
        tokens=frozenset({TOKEN, OTHER_TOKEN}),
        control_token=CONTROL_TOKEN,
    )


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """A client authenticated as the demo caller, with the provider clock frozen at NOW."""
    app = create_app(settings)
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as test_client:
        control(test_client, "PUT", "/clock", {"now": NOW, "frozen": True})
        yield test_client
