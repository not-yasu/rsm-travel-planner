"""The permission matrix of ADR-0017, row by row, and the USD wire format of ADR-0012."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from travel_planner.access.policy import MINIMUM_ROLE, Action, Role, allows
from travel_planner.money import Money, format_amount, usd

# Transcribed from the table in docs/adr/0017-authorization.md: viewer, editor, organizer.
MATRIX = {
    Action.READ_TRIP: (True, True, True),
    Action.SEARCH: (True, True, True),
    Action.SUBSCRIBE: (True, True, True),
    Action.DOWNLOAD_DOCUMENTS: (True, True, True),
    Action.EDIT_ITINERARY: (False, True, True),
    Action.REQUEST_BOOKINGS: (False, True, True),
    Action.GENERATE_DOCUMENTS: (False, True, True),
    Action.EDIT_TRIP: (False, False, True),
    Action.MANAGE_MEMBERS: (False, False, True),
}


@pytest.mark.parametrize("action", list(Action))
def test_the_policy_matches_the_documented_matrix(action: Action) -> None:
    granted = tuple(allows(role, action) for role in (Role.VIEWER, Role.EDITOR, Role.ORGANIZER))

    assert granted == MATRIX[action]


def test_every_action_has_a_rule() -> None:
    assert set(MINIMUM_ROLE) == set(Action) == set(MATRIX)


def test_money_is_a_decimal_string_with_two_digits_on_the_wire() -> None:
    money = Money.model_validate({"amount": "420.10", "currency": "USD"})

    assert money.amount == Decimal("420.10")
    assert money.model_dump(mode="json") == {"amount": "420.10", "currency": "USD"}
    assert usd(Decimal("7")).model_dump(mode="json") == {"amount": "7.00", "currency": "USD"}


@pytest.mark.parametrize("amount", [420.1, 420, "420.1", "420", "0420.10", "4e2", " 420.10", ""])
def test_money_rejects_numbers_and_other_notations(amount: object) -> None:
    with pytest.raises(ValidationError, match="two decimals"):
        Money.model_validate({"amount": amount, "currency": "USD"})


def test_formatting_never_rounds_silently() -> None:
    assert format_amount(Decimal("33.3")) == "33.30"
    with pytest.raises(ValueError, match="round it explicitly"):
        format_amount(Decimal("33.335"))
