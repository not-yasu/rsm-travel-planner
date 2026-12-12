"""USD amounts: the wire format and, as they are needed, the only rounding rules (ADR-0012).

Amounts are ``Decimal`` in Python, ``NUMERIC(12,2)`` in PostgreSQL and decimal strings with
exactly two fractional digits in JSON, the same shape as the provider's ``Money``. JSON
numbers are rejected: a float cannot represent most cent values exactly.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, PlainSerializer, WithJsonSchema

CENT = Decimal("0.01")
# What NUMERIC(12,2) holds.
MAX_AMOUNT = Decimal("9999999999.99")
AMOUNT_PATTERN = r"^(0|[1-9][0-9]*)\.[0-9]{2}$"
_AMOUNT = re.compile(AMOUNT_PATTERN)


def parse_amount(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value):
        raise ValueError('send the amount as a string with two decimals, such as "420.00"')
    amount = Decimal(value)
    if amount > MAX_AMOUNT:
        raise ValueError(f"the amount cannot exceed {MAX_AMOUNT}")
    return amount


def format_amount(amount: Decimal) -> str:
    """The wire form of an amount that is already whole cents; it never rounds."""
    cents = amount.quantize(CENT)
    if cents != amount:
        raise ValueError(f"{amount} is not a whole number of cents; round it explicitly first")
    return str(cents)


Amount = Annotated[
    Decimal,
    BeforeValidator(parse_amount),
    PlainSerializer(format_amount, return_type=str),
    WithJsonSchema({"type": "string", "pattern": AMOUNT_PATTERN, "examples": ["420.00"]}),
]


class Money(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    amount: Amount
    currency: Literal["USD"]


def usd(amount: Decimal) -> Money:
    return Money(amount=amount, currency="USD")
