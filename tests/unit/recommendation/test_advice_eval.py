"""Which lap the evaluation of live advice chooses its cars on."""

from __future__ import annotations

import polars as pl
import pytest

from apex.recommendation.advice_eval import chosen_on


def laps(*numbers: int) -> pl.DataFrame:
    return pl.DataFrame({"lap": [n for n in numbers for _ in range(2)]})


def test_the_cars_are_chosen_early_in_the_race() -> None:
    assert chosen_on(laps(*range(1, 58)), 57) == 11
    assert chosen_on(laps(*range(1, 12)), 11) == 3


def test_missing_laps_move_the_choice_to_the_next_known_one() -> None:
    """Miami 2025: the source lacks laps 2 to 24."""
    assert chosen_on(laps(1, *range(25, 58)), 57) == 24


def test_a_race_without_later_laps_cannot_be_scored() -> None:
    with pytest.raises(LookupError, match="no laps"):
        chosen_on(laps(1, 2), 57)
