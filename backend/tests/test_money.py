"""The rounding rules of ADR-0012: one rule, applied once, to derived values only."""

from __future__ import annotations

from decimal import Decimal

import pytest

from travel_planner.money import percent, round_half_up, split


@pytest.mark.parametrize(
    ("value", "rounded"),
    [
        ("0.125", "0.13"),  # half-even would give 0.12
        ("0.135", "0.14"),
        ("0.124999", "0.12"),
        ("2.675", "2.68"),  # 2.675 as a float is 2.67499999...
        ("-0.125", "-0.13"),
        ("14.32", "14.32"),
    ],
)
def test_halves_are_rounded_away_from_zero_to_hundredths(value: str, rounded: str) -> None:
    assert round_half_up(Decimal(value)) == Decimal(rounded)


@pytest.mark.parametrize(
    ("part", "whole", "result"),
    [
        ("358.00", "2500.00", "14.32"),
        ("358.00", "300.00", "119.33"),
        ("1.00", "800.00", "0.13"),  # 0.125
        ("0.00", "100.00", "0.00"),
        ("200.00", "3.00", "6666.67"),
    ],
)
def test_a_percentage_is_rounded_once_at_the_end(part: str, whole: str, result: str) -> None:
    assert percent(Decimal(part), Decimal(whole)) == Decimal(result)


def test_a_percentage_of_nothing_is_refused() -> None:
    with pytest.raises(ValueError, match="undefined"):
        percent(Decimal(1), Decimal(0))


@pytest.mark.parametrize(
    ("total", "parts", "shares"),
    [
        ("100.00", 3, ["33.34", "33.33", "33.33"]),
        ("358.00", 3, ["119.34", "119.33", "119.33"]),
        ("0.02", 3, ["0.01", "0.01", "0.00"]),
        ("70.00", 1, ["70.00"]),
        ("-100.00", 3, ["-33.34", "-33.33", "-33.33"]),
    ],
)
def test_a_split_gives_the_left_over_cents_to_the_first_shares(
    total: str, parts: int, shares: list[str]
) -> None:
    assert split(Decimal(total), parts) == [Decimal(share) for share in shares]


def test_every_split_adds_up_to_its_total_and_its_shares_differ_by_at_most_a_cent() -> None:
    # Every total from 0.00 to 30.00 among 1 to 20 travelers (the limits of a trip).
    for cents in range(3001):
        total = Decimal(cents) / 100
        for parts in range(1, 21):
            shares = split(total, parts)
            assert len(shares) == parts
            assert sum(shares, Decimal(0)) == total, (total, parts)
            assert max(shares) - min(shares) <= Decimal("0.01"), (total, parts)
            assert all(share == share.quantize(Decimal("0.01")) for share in shares)
            # Reproducible: the same input always gives the same shares, largest first.
            assert shares == sorted(shares, reverse=True)


@pytest.mark.parametrize(("total", "parts"), [("1.005", 2), ("1.00", 0)])
def test_a_split_refuses_fractions_of_a_cent_and_no_parts(total: str, parts: int) -> None:
    with pytest.raises(ValueError, match=r"cent|part"):
        split(Decimal(total), parts)
