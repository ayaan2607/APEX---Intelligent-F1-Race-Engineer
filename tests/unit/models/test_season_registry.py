"""The frozen registration rules of the season check (decision N2)."""

from __future__ import annotations

from typing import Any

import pytest

from apex.models.season_registry import Adaptation, passing_ways, planner_no_worse

EVENTS = ["2026-12", "2026-13"]


def _models(**losses: tuple[str, float, float]) -> dict[str, Any]:
    families = {
        name: {
            "loss": "log loss",
            "baselines": {},
            "ways": {"old": {"loss": old}, way: {"loss": new}},
        }
        for name, (way, old, new) in losses.items()
    }
    return {
        "events": EVENTS,
        "ways": {name: way for name, (way, _, _) in losses.items()},
        "families": families,
    }


def _strategy(
    ways: dict[str, str], forecast: tuple[float, float], points: tuple[float, float]
) -> dict[str, Any]:
    return {
        "events": EVENTS,
        "ways": ways,
        "forecast_difference": {"old": forecast[0], "adapted": forecast[1]},
        "decision_difference": {"old": points[0], "adapted": points[1]},
    }


def test_planner_tolerances() -> None:
    assert planner_no_worse(_strategy({}, (2.0, 2.02), (8.0, 7.95)))
    assert not planner_no_worse(_strategy({}, (2.0, 2.021), (8.0, 8.0)))
    assert not planner_no_worse(_strategy({}, (2.0, 2.0), (8.0, 7.94)))


def test_rule_one_keeps_a_worse_model_old() -> None:
    models = _models(
        pace=("weighted_3", 0.52, 0.51),
        tyre=("old", 1.1, 1.1),
        response=("refit", 0.374, 0.379),
        start=("weighted_10", 0.0618, 0.0618),
    )
    planner = {"response": "refit", "start": "weighted_10"}
    found = passing_ways(models, _strategy(planner, (2.0, 1.9), (8.0, 8.1)))
    assert found == {"pace": "weighted_3", "start": "weighted_10"}


def test_rule_two_keeps_every_planner_model_old() -> None:
    models = _models(pace=("weighted_3", 0.52, 0.51), start=("weighted_10", 0.07, 0.06))
    found = passing_ways(models, _strategy({"start": "weighted_10"}, (2.0, 2.1), (8.0, 8.1)))
    assert found == {"pace": "weighted_3"}


def test_reports_of_different_designs_are_refused() -> None:
    models = _models(start=("weighted_10", 0.07, 0.06))
    with pytest.raises(ValueError, match="same design"):
        passing_ways(models, _strategy({"start": "refit"}, (2.0, 2.0), (8.0, 8.0)))


def test_adaptation_records_the_way() -> None:
    check = {
        "loss": "RPS",
        "baselines": {},
        "ways": {"old": {"loss": 2}, "weighted_10": {"loss": 1}},
    }
    found = Adaptation("start", "weighted_10", 2026, "2026-24", check)
    assert found.copies == 10
    assert found.config()["season_check"] == {
        "way": "weighted_10",
        "season": 2026,
        "until": "2026-24",
        "copies": 10,
    }
    assert found.metrics()["season_check"]["adapted"] == {"loss": 1}
