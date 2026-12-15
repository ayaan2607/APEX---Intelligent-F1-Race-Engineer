"""Pace model and anomaly detector training and registration against a scratch database."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from sqlalchemy import Engine

from apex.core.clock import ManualClock
from apex.models.anomaly import AnomalyConfig
from apex.models.pace_registry import (
    load_detector,
    load_pace_laps,
    load_pace_model,
    load_retirements,
    train_pace_model,
)
from apex.models.pace_training import PaceConfig
from apex.models.protocols import PaceQuery, PastLap
from apex.models.registry import format_model_versions, model_versions
from tests.integration.test_tyre_model import _write_features
from tests.integration.test_tyre_model import engine as tyre_engine  # noqa: F401

pytestmark = pytest.mark.integration

CONFIG = PaceConfig(
    selection_seasons=(2023,),
    test_seasons=(2024,),
    folds=3,
    inner_folds=2,
    candidates=({"model": "linear", "race_window": 3},),
)
ANOMALY = AnomalyConfig(alarm_rates=(20.0,), injected_losses=(2.0,), detection_window=6)


@pytest.fixture
def engine(tyre_engine: Engine) -> Engine:  # noqa: F811
    return tyre_engine


def test_train_registers_both_once_and_reloads(engine: Engine, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _write_features(data_dir)
    clock = ManualClock(datetime(2026, 12, 15, 12, tzinfo=UTC))
    messages: list[str] = []

    result = train_pace_model(
        engine, data_dir, CONFIG, ANOMALY, "abc123", clock, log=messages.append
    )
    assert result.created
    assert (result.pace_version, result.anomaly_version) == (1, 1)
    assert result.report is not None
    pace_report = result.report["pace"]
    assert set(pace_report["forward"]) == {
        "persistence",
        "tyre_persistence(race_window=3)",
        "linear(race_window=3)",
    }
    point = result.report["anomaly"]["operating_points"][0]
    assert set(point["injection"]) == {"0.0", "2.0"}
    assert point["retirements"]["incident"]["retirements"] == 0  # no results stored

    pace_rows = model_versions(engine, "pace")
    anomaly_rows = model_versions(engine, "anomaly")
    assert len(pace_rows) == len(anomaly_rows) == 1
    assert anomaly_rows[0]["config"]["pace_version"] == 1
    assert pace_rows[0]["mlflow_run_id"]
    assert anomaly_rows[0]["mlflow_run_id"]
    assert (data_dir / "models/pace/v1/evaluation.json").exists()
    table = format_model_versions(pace_rows + anomaly_rows)
    assert "pace" in table
    assert "anomaly" in table

    again = train_pace_model(engine, data_dir, CONFIG, ANOMALY, "abc123", clock, use_mlflow=False)
    assert not again.created
    assert (again.pace_version, again.anomaly_version) == (1, 1)
    assert len(model_versions(engine, "pace")) == 1

    model = load_pace_model(engine, data_dir)
    detector = load_detector(engine, data_dir)
    assert model.version == 1
    assert detector.pace_version == 1
    laps, _ = load_pace_laps(data_dir / "processed", (2024,))
    car = laps.filter(
        (pl.col("session_id") == "2024-01-R") & (pl.col("driver_id") == "driver_1")
    ).sort("lap")
    history = tuple(
        PastLap(
            lap=r["lap"],
            compound=r["compound"],
            tyre_age_laps=r["age"],
            stint_number=1,
            stint_lap=r["stint_lap"],
            track_temp_c=r["track_temp_c"],
            lap_time_s=r["y"],
        )
        for r in car.filter(pl.col("lap") < 10).iter_rows(named=True)
    )
    query = PaceQuery(
        circuit_id="alpha",
        lap=10,
        compound=history[-1].compound,
        tyre_age_laps=history[-1].tyre_age_laps + 1,
        stint_number=1,
        stint_lap=history[-1].stint_lap + 1,
        track_temp_c=35.0,
        last_lap_green=True,
        history=history,
    )
    forecast = model.next_lap(query)
    low, high = forecast.interval(0.95)
    assert low < forecast.median_s < high
    alarms = detector.detect(model.calibrated.score(laps))
    assert "alarm" in alarms.columns

    (data_dir / "models/anomaly/v1/detector.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="registered hash"):
        load_detector(engine, data_dir)
    with pytest.raises(LookupError):
        load_pace_model(engine, data_dir, version=2)


def test_retirements_load_empty_without_results(engine: Engine) -> None:
    frame = load_retirements(engine, (2024,))
    assert frame.height == 0
    assert frame.columns == ["session_id", "driver_id", "car_number", "last_lap", "cause"]
