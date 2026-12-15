"""Outcomes and scores of the rival stop forecast on synthetic races."""

from __future__ import annotations

import polars as pl
import pytest

from apex.intelligence.rival_eval import (
    _outcome,
    check_targets,
    forecast_rows,
    planned_stop,
    score_season,
    summarise,
)
from tests.unit.models.test_stop_policy import LAPS, features

PLANS = ({"c0": [(0.0, "medium"), (0.5, "hard")]}, [(0.0, "medium"), (0.4, "hard")])


def test_next_stop_and_tyre_are_read_from_later_laps() -> None:
    frame = features(races=1, cars=3)
    rows = forecast_rows(frame)
    stops = frame.filter(pl.col("label_is_pit_in_lap"))
    for driver, lap in stops.select("driver_id", "lap").iter_rows():
        before = rows.filter((pl.col("driver_id") == driver) & (pl.col("lap") <= lap))
        assert before["next_stop"].unique().to_list() == [lap]
        assert before["next_tyre"].unique().to_list() == ["hard"]
        after = rows.filter((pl.col("driver_id") == driver) & (pl.col("lap") > lap))
        assert after["next_stop"].is_null().all()


def test_a_window_cut_short_by_a_retirement_is_unknown() -> None:
    frame = features(races=1, cars=2).with_columns(label_is_pit_in_lap=pl.lit(False))
    frame = frame.filter((pl.col("driver_id") == "d0") | (pl.col("lap") <= 20))
    rows = forecast_rows(frame).with_columns(total_laps=pl.lit(LAPS)).sort("driver_id", "lap")
    outcome = dict(zip(rows.select("driver_id", "lap").rows(), _outcome(rows, 5), strict=True))
    assert outcome["d1", 16] == 0.0
    assert outcome["d1", 17] != outcome["d1", 17]  # NaN: laps 17-21 were not all driven
    assert outcome["d0", 17] == 0.0


def test_planned_stop_uses_the_circuit_and_moves_overdue_stops() -> None:
    row = {"circuit_id": "c0", "total_laps": 40, "lap": 11, "stops": 0}
    assert planned_stop(PLANS, row) == 20
    assert planned_stop(PLANS, {**row, "circuit_id": "new"}) == 16
    late = planned_stop(PLANS, {**row, "lap": 31})
    assert late is not None
    assert late > 30
    assert planned_stop(PLANS, {**row, "stops": 1}) is None


def test_scores_and_targets() -> None:
    train, test = forecast_rows(features(races=10)), forecast_rows(features(races=4, seed=9))
    scores = score_season(train, test, PLANS)
    assert scores.height == test.height
    found = summarise(scores)
    five = found["within_5"]
    assert five["updated"]["log_loss"] < five["rate"]["log_loss"]
    assert found["races"] == 4
    targets = check_targets(found)
    assert len(targets) == 5
    assert targets["stop_beats_rate"]["met"]
    assert targets["stop_calibration"]["reference"] == pytest.approx(0.03)


def test_forecasts_do_not_use_later_laps_of_the_race() -> None:
    train, race = forecast_rows(features(races=10)), features(races=1, seed=9)
    columns = [f"updated_{h}" for h in (1, 3, 5, 10)]
    whole = score_season(train, forecast_rows(race), PLANS)
    changed = race.with_columns(
        label_is_pit_in_lap=pl.when(pl.col("lap") > 20)
        .then(pl.lit(False))
        .otherwise(pl.col("label_is_pit_in_lap"))
    )
    other = score_season(train, forecast_rows(changed), PLANS)
    early = pl.col("lap") <= 21
    keys = ["driver_id", "lap"]
    assert (
        whole.filter(early)
        .sort(keys)
        .select(*keys, *columns)
        .equals(other.filter(early).sort(keys).select(*keys, *columns))
    )
