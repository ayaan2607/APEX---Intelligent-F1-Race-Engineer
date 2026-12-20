"""Rules for choosing a stop forecast (Milestone 27)."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.intelligence.stop_versions import compare, high_chances, window_loss

RACES = np.array(["a", "a", "b", "b", "c", "c"])


def test_a_version_takes_over_only_with_enough_gain_in_most_races() -> None:
    old = np.ones(6)
    assert compare(old * 0.99, old, RACES)["takes_over"]
    assert not compare(old * 0.996, old, RACES)["takes_over"], "gain below 0.5 %"
    one_race = np.array([0.5, 0.5, 1.01, 1.01, 1.01, 1.01])
    assert not compare(one_race, old, RACES)["takes_over"], "one race carries the gain"


def _scores() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "event_id": ["a", "a", "b"],
            "stopped_3": [1.0, 0.0, 1.0],
            "stopped_5": [1.0, 0.0, float("nan")],
            "updated_3": [0.5, 0.5, 0.9],
            "updated_5": [0.5, 0.5, 0.9],
        }
    )


def test_windows_with_an_unknown_outcome_are_left_out() -> None:
    loss, races = window_loss(_scores())
    assert loss == pytest.approx([np.log(2), np.log(2)])
    assert races.tolist() == ["a", "a"]
    assert high_chances(_scores(), 5) == {"n": 2, "races": 1, "forecast": 0.5, "real": 0.5}
