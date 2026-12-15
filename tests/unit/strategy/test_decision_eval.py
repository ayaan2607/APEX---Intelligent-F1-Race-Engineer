"""Pieces of the decision evaluation that need no fitted models."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.strategy.decision_eval import (
    check_targets,
    clustered_interval,
    decision_laps,
    neutral_schedule,
    summarise_decisions,
    summarise_forecasts,
)


def laps(status: dict[int, str], total: int = 50) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"lap": lap, "driver_id": d, "label_track_status_worst": status.get(lap, "green")}
            for lap in range(1, total + 1)
            for d in ("a", "b", "c")
        ]
    )


def test_schedule_follows_the_status_most_cars_saw() -> None:
    rows = laps({12: "safety_car", 13: "safety_car", 30: "vsc", 31: "vsc_ending"})
    odd = rows.with_columns(
        label_track_status_worst=pl.when((pl.col("lap") == 20) & (pl.col("driver_id") == "a"))
        .then(pl.lit("vsc"))
        .otherwise(pl.col("label_track_status_worst"))
    )
    schedule = neutral_schedule(odd, 50)
    assert len(schedule) == 51
    assert {lap: s for lap, s in enumerate(schedule) if s} == {12: 1, 13: 1, 30: 2, 31: 2}


def test_decisions_at_fractions_and_deployments_but_not_before_a_red_flag() -> None:
    rows = laps({12: "safety_car", 13: "safety_car", 47: "vsc"})
    assert decision_laps(rows, 50) == [
        (10, "scheduled"),
        (12, "neutral"),
        (20, "scheduled"),
        (30, "scheduled"),
    ]
    assert decision_laps(laps({25: "red"}), 50) == [(30, "scheduled")]


def test_interval_resamples_whole_races() -> None:
    groups = np.repeat([f"r{i}" for i in range(20)], 30)
    rng = np.random.default_rng(1)
    effect = np.repeat(rng.normal(0.5, 1.0, 20), 30)
    low, high = clustered_interval(effect, groups)
    assert low < effect.mean() < high
    # Thirty identical decisions per race carry the information of one.
    assert high - low > 0.4


def decisions(gain: float) -> pl.DataFrame:
    rows: list[dict[str, Any]] = []
    for race in range(6):
        for k in range(4):
            base = 5.0 + k
            rows.append(
                {
                    "event_id": f"2025-0{race}",
                    "kind": "neutral" if k == 3 else "scheduled",
                    "points_chosen": base + gain,
                    "points_usual": base,
                    "points_actual": base + 0.5,
                    "position_chosen": 5.0 - gain,
                    "position_usual": 5.0,
                    "position_actual": 4.8,
                    "real_position": 5,
                    "checks": 10,
                    "stable": 9,
                    "seconds": 1.0 + k,
                }
            )
    return pl.DataFrame(rows)


def test_summary_and_targets() -> None:
    good = summarise_decisions(decisions(0.3))
    assert good["all"]["chosen_vs_usual"]["points"] == pytest.approx(0.3)
    assert good["all"]["chosen_vs_actual"]["points"] == pytest.approx(-0.2)
    assert good["neutral"]["chosen_vs_usual"]["n"] == 6
    assert good["stable_share"] == 0.9
    assert good["replay_world"]["position_bias"] == pytest.approx(-0.2)
    forecasts = summarise_forecasts(
        pl.DataFrame(
            {
                "event_id": ["a", "b", "a", "b"],
                "fraction": [0.8, 0.8, 0.2, 0.2],
                "mae_order": [1.0, 1.0, 2.0, 2.0],
                "mae_policy": [1.0, 1.08, 2.0, 2.0],
            }
        )
    )
    assert list(forecasts) == ["0.2", "0.8"]
    targets = check_targets(forecasts, good, 6.0)
    assert {k: v["met"] for k, v in targets.items()} == {
        "forecast/0.2": False,
        "forecast/0.8": True,
        "decisions_beat_usual": True,
        "stability": True,
        "speed": False,
    }
    worse = check_targets(forecasts, summarise_decisions(decisions(0.0)), None)
    assert not worse["decisions_beat_usual"]["met"]
    assert "speed" not in worse
