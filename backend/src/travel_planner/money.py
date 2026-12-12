"""USD amounts: the wire format and the only rounding rules (ADR-0012).

Amounts are ``Decimal`` in Python, ``NUMERIC(12,2)`` in PostgreSQL and decimal strings with
exactly two fractional digits in JSON, the same shape as the provider's ``Money``. JSON
numbers are rejected: a float cannot represent most cent values exactly.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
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


def round_half_up(value: Decimal) -> Decimal:
    """The one rounding rule: to hundredths, halves away from zero (0.125 -> 0.13).

    Only derived values are rounded, once, at the end. Sums of amounts are exact.
    """
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def percent(part: Decimal, whole: Decimal) -> Decimal:
    """``part`` as a percentage of ``whole``, rounded once with ``round_half_up``."""
    if whole <= 0:
        raise ValueError("a percentage of nothing is undefined")
    return round_half_up(part * 100 / whole)


def split(total: Decimal, parts: int) -> list[Decimal]:
    """Share a whole-cent total among ``parts`` so the shares add up to it exactly.

    Largest remainder with equal weights: every share gets the same whole cents, and the
    cents left over go one each to the first shares. 100.00 / 3 -> 33.34, 33.33, 33.33.
    """
    if parts < 1:
        raise ValueError("split among at least one part")
    cents = int(total / CENT)
    if Decimal(cents) * CENT != total:
        raise ValueError(f"{total} is not a whole number of cents")
    sign = -1 if cents < 0 else 1
    base, left_over = divmod(abs(cents), parts)
    return [sign * Decimal(base + (1 if index < left_over else 0)) * CENT for index in range(parts)]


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
