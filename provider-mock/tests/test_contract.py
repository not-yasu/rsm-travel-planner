"""Property-based check of the mock against the supplied contract, used unchanged.

Schemathesis generates requests from docs/assignment/openAPI.json and verifies that every
response uses a documented status code, content type, headers and schema.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import schemathesis
from hypothesis import settings
from schemathesis.checks import positive_data_acceptance
from schemathesis.schemas import BaseSchema

from provider_mock.app import create_app
from provider_mock.config import Settings
from tests.support import TOKEN

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "assignment" / "openAPI.json"


@pytest.fixture(scope="module")
def contract_schema(tmp_path_factory: pytest.TempPathFactory) -> BaseSchema:
    """The supplied contract, with requests sent to a fresh mock in-process (ASGI)."""
    database = tmp_path_factory.mktemp("contract") / "provider-mock.sqlite3"
    loaded = schemathesis.openapi.from_path(CONTRACT)
    loaded.app = create_app(Settings(database_path=database))
    return loaded


schema = schemathesis.pytest.from_fixture("contract_schema")


@schema.parametrize()
@settings(max_examples=60, deadline=None)
def test_responses_conform_to_the_contract(case: schemathesis.Case[Any]) -> None:
    # The contract's prose rejects some schema-valid searches with 400 (an unknown
    # providerId, endsOn before startsOn), so "schema-valid means accepted" does not hold
    # for that operation. Those rules have their own tests in test_search.py.
    excluded = [positive_data_acceptance] if case.operation.path == "/offers/search" else []
    case.call_and_validate(headers={"Authorization": f"Bearer {TOKEN}"}, excluded_checks=excluded)
