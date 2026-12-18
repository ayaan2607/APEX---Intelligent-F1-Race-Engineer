"""Old against adapted planner: what each may learn from, and paired scores."""

from __future__ import annotations

import polars as pl
import pytest

from apex.strategy.season_eval import SeasonConfig, _labelled, after, paired

CONFIG = SeasonConfig(2026, (2023, 2024, 2025), ("2026-03", "2026-04"), last_event="2026-11")


def test_the_old_planner_never_learns_from_the_new_season() -> None:
    old = CONFIG.decision_config("old", "2026-04")
    assert (old.train_seasons, old.until) == ((2023, 2024, 2025), None)


def test_the_adapted_planner_learns_only_from_earlier_races() -> None:
    adapted = CONFIG.decision_config("adapted", "2026-04")
    assert (adapted.train_seasons, adapted.until) == ((2023, 2024, 2025, 2026), "2026-04")


def test_the_replay_world_stops_at_the_last_allowed_race() -> None:
    for arm in ("old", "adapted"):
        assert CONFIG.decision_config(arm, "2026-03").replay_until == "2026-12"
    assert after("2026-09") == "2026-10"


def test_sealed_races_cannot_be_scored() -> None:
    with pytest.raises(ValueError, match="2026-12"):
        SeasonConfig(2026, (2025,), ("2026-12",), last_event="2026-11")
    with pytest.raises(ValueError, match="2025-01"):
        SeasonConfig(2026, (2024,), ("2025-01",), last_event="2026-11")
    with pytest.raises(ValueError, match="race by race"):
        SeasonConfig(2026, (2025, 2026), ("2026-01",), last_event="2026-11")


def test_planners_are_compared_on_the_same_cases() -> None:
    scores = pl.DataFrame(
        {
            "arm": ["old", "old", "adapted", "adapted"],
            "event_id": ["a", "b", "a", "c"],
            "value": [2.0, 100.0, 1.0, 50.0],
        }
    )
    found = paired(scores, "value")
    assert (found["n"], found["old"], found["adapted"]) == (1, 2.0, 1.0)
    assert found["difference"] == -1.0
    assert paired(scores.filter(pl.col("event_id") == "b"), "value") == {"n": 0}


def test_a_race_without_attempts_adds_no_row() -> None:
    assert _labelled(pl.DataFrame(), event_id="2026-05").height == 0
    assert _labelled(pl.DataFrame({"x": [1]}), event_id="2026-05").row(0) == (1, "2026-05")


def test_every_planner_model_needs_its_way() -> None:
    with pytest.raises(ValueError, match="ways needed"):
        SeasonConfig(
            2026, (2025,), ("2026-01",), last_event="2026-11", ways={"start": "weighted_10"}
        )


PLANNER_WAYS = {
    "stop_policy": "old",
    "response": "old",
    "safety_car": "old",
    "overtake": "old",
    "start": "old",
    "practice_pace": "old",
    "practice_wear": "old",
}


def test_a_variant_may_replace_its_model() -> None:
    ways = {**PLANNER_WAYS, "pit_loss_split": "weighted_3"}
    SeasonConfig(2026, (2025,), ("2026-01",), last_event="2026-11", ways=ways)
    with pytest.raises(ValueError, match="ways needed"):
        SeasonConfig(
            2026,
            (2025,),
            ("2026-01",),
            last_event="2026-11",
            ways={**ways, "pit_loss": "old"},
        )


def test_a_kept_planner_differs_only_in_its_models() -> None:
    ways = {**PLANNER_WAYS, "pit_loss_split": "weighted_3"}
    config = SeasonConfig(
        2026, (2025,), ("2026-05",), last_event="2026-11", ways=ways, refit_planner=False
    )
    assert config.decision_config("adapted", "2026-05") == config.decision_config("old", "2026-05")
    with pytest.raises(ValueError, match="what differs"):
        SeasonConfig(2026, (2025,), ("2026-05",), last_event="2026-11", refit_planner=False)
