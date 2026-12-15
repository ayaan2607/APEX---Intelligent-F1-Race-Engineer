"""Scoring joint against separate decisions in the replay world."""

from __future__ import annotations

from dataclasses import replace

import polars as pl
import pytest

from apex.simulation.engine import simulate
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.decision_eval import DecisionConfig
from apex.strategy.team import TeamConfig
from apex.strategy.team_eval import (
    TeamEvalConfig,
    check_team_targets,
    replay_pairs,
    summarise_teams,
)
from apex.strategy.team_runs import decide_team_at, teams_of
from tests.unit.strategy.test_optimiser import CONFIG as SINGLE
from tests.unit.strategy.test_team import setup

CONFIG = TeamEvalConfig(
    DecisionConfig(iterations=60), TeamConfig(optimiser=replace(SINGLE, reaction_laps=0))
)


def _scores() -> pl.DataFrame:
    base = {
        "lap": 10,
        "places_joint": 5.0,
        "places_separate": 5.5,
        "predicted_gain": 0.3,
        "worst_change": -0.2,
        "acts_now": False,
    }
    rows = [
        ("2024-01", "scheduled", True, "stop together", 12.0, 10.0),
        ("2024-01", "neutral", False, "staggered", 8.0, 8.0),
        ("2024-02", "scheduled", True, "staggered", 4.0, 5.0),
    ]
    names = (
        "event_id",
        "kind",
        "coordinated",
        "separate_kind",
        "points_joint",
        "points_separate",
    )
    return pl.DataFrame([{**base, **dict(zip(names, r, strict=True))} for r in rows])


def test_pairs_of_different_lengths_are_replayed_with_the_same_draws() -> None:
    world = setup()
    now, twice = ((12, "hard"),), ((12, "hard"), (20, "soft"))
    finish = replay_pairs(world, ("d2", "d3"), [(now, twice), (now, ()), (now, twice)], CONFIG)
    assert finish.shape == (3, 60, 2)
    assert (finish[0] == finish[2]).all()
    # The other cars keep the plans of the world.
    assert simulate(world, 5).position.shape == (5, 6)


def test_summary_counts_teams_and_the_targets_use_it() -> None:
    summary = summarise_teams(_scores())
    assert (summary["decisions"], summary["races"], summary["coordinated"]) == (3, 2, 2)
    assert summary["changes_next_lap"] == 0
    assert summary["all"]["points"] == pytest.approx(1 / 3, abs=1e-4)
    assert summary["when_coordinated"]["points"] == 0.5
    assert summary["separate_stops_together"]["n"] == 1
    assert summary["worst_forecast_change"] == -0.2
    cost = {"mae_s": 3.0, "mae_no_extra_loss_s": 4.0}
    targets = check_team_targets(cost, summary, 0.5, 11.0)
    assert {k: v["met"] for k, v in targets.items()} == {
        "double_stop_cost": True,
        "joint_not_worse": True,
        "driver_limit": True,
        "speed": False,
    }
    assert not check_team_targets(cost, summary, 0.1, None)["driver_limit"]["met"]


def test_one_car_left_has_nothing_to_coordinate() -> None:
    rows = pl.DataFrame({"driver_id": ["a", "a", "b"], "team_id": ["x", "x", "y"]})
    assert teams_of(rows) == {"a": "x", "b": "y"}
    empty = RaceSnapshot("2025-01-R", "test", 10, 30, "green", 35.0, ())
    with pytest.raises(LookupError, match="nothing to coordinate"):
        decide_team_at(None, empty, rows, {}, "x", 7.0, TeamConfig())  # type: ignore[arg-type]
