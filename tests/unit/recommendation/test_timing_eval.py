"""Summary of on-time against full-field decisions."""

from __future__ import annotations

import polars as pl
import pytest

from apex.recommendation.timing_eval import summarise_timing


def scores(loss: float) -> pl.DataFrame:
    n = 12
    return pl.DataFrame(
        {
            "event_id": [f"2024-{k % 4:02d}" for k in range(n)],
            "points_on_time": [10.0 - loss] * n,
            "points_at_line": [9.0] * n,
            "recalculated": [int(k < 3) for k in range(n)],
            "points_full_field": [10.0] * n,
            "same_plan": [k % 4 != 0 for k in range(n)],
            "same_next_lap": [True] * n,
            "waited_s": [40.0] * n,
        }
    )


def test_the_target_allows_a_small_loss() -> None:
    small = summarise_timing(scores(0.04))
    assert small["points"] == pytest.approx(-0.04)
    assert small["interval90"] == [-0.04, -0.04]
    assert (small["decisions"], small["races"], small["same_plan"]) == (12, 4, 0.75)
    assert small["target_met"]
    assert (small["points_at_line_only"], small["recalculated"]) == (-1.0, 3)
    assert not summarise_timing(scores(0.06))["target_met"]
