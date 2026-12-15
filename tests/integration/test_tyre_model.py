"""Tyre model training and registration against a scratch database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, insert

from apex.core.clock import ManualClock
from apex.features import laps as lap_features
from apex.models.protocols import StintQuery
from apex.models.registry import (
    format_model_versions,
    load_tyre_model,
    model_versions,
    train_tyre_model,
)
from apex.models.tyre_training import TyreConfig
from apex.storage import schema
from tests.integration.test_openf1_ingest import _truncate_all
from tests.unit.models import synthetic

pytestmark = pytest.mark.integration

CONFIG = TyreConfig(
    selection_seasons=(2023,),
    test_seasons=(2024,),
    folds=3,
    inner_folds=2,
    candidates=(
        {"model": "circuit_linear", "ridge": 1e3, "curvature": False},
        {"model": "circuit_linear", "ridge": 1e5, "curvature": False},
    ),
)


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(schema.feature_set).values(
                feature_set=lap_features.FEATURE_SET,
                version=lap_features.VERSION,
                description="test",
                columns={},
                definition_sha256="0" * 64,
                created_at=datetime(2026, 12, 15, tzinfo=UTC),
            )
        )
    yield migrated_engine
    _truncate_all(migrated_engine)


def _write_features(data_dir: Path) -> None:
    for season in (2023, 2024):
        frame = synthetic.features(races=6, season=season, noise=0.1)
        for (session_id,), part in frame.group_by("session_id"):
            path = (
                data_dir
                / "processed/features"
                / lap_features.FEATURE_SET
                / f"v{lap_features.VERSION}"
                / f"season={season}/session_id={session_id}/data.parquet"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            part.sort("driver_id", "lap").write_parquet(path)


def test_train_registers_once_logs_and_reloads(engine: Engine, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _write_features(data_dir)
    clock = ManualClock(datetime(2026, 12, 15, 12, tzinfo=UTC))
    messages: list[str] = []

    result = train_tyre_model(engine, data_dir, CONFIG, "abc123", clock, log=messages.append)

    assert result.created
    assert result.version == 1
    assert result.report is not None
    assert set(result.report["forward"]) == {
        "flat",
        "global_linear",
        result.report["chosen"],
    }
    assert result.mlflow_run_id
    assert (data_dir / "mlflow/mlflow.db").exists()
    rows = model_versions(engine, "tyre")
    assert len(rows) == 1
    row = rows[0]
    assert row["artefact_path"] == "tyre/v1/model.json"
    assert row["training_files"] == 12
    assert row["training_rows"] > 0
    assert row["code_version"] == "abc123"
    assert row["mlflow_run_id"] == result.mlflow_run_id
    assert "tyre" in format_model_versions(rows)

    again = train_tyre_model(engine, data_dir, CONFIG, "abc123", clock, use_mlflow=False)
    assert not again.created
    assert again.version == 1
    assert len(model_versions(engine, "tyre")) == 1

    model = load_tyre_model(engine, data_dir)
    assert model.version == 1
    query = StintQuery(
        "alpha", "medium", lap=10, tyre_age_laps=8, stint_lap=8, track_temp_c=35.0, laps_ahead=5
    )
    assert len(model.stint_forecast(query).mean_delta_s) == 5

    (data_dir / "models/tyre/v1/model.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="registered hash"):
        load_tyre_model(engine, data_dir)
    with pytest.raises(LookupError):
        load_tyre_model(engine, data_dir, version=2)


def test_new_code_version_registers_a_new_version(engine: Engine, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _write_features(data_dir)
    clock = ManualClock(datetime(2026, 12, 15, 12, tzinfo=UTC))
    first = train_tyre_model(engine, data_dir, CONFIG, "abc", clock, use_mlflow=False)
    second = train_tyre_model(engine, data_dir, CONFIG, "def", clock, use_mlflow=False)
    assert (first.version, second.version) == (1, 2)
    assert first.mlflow_run_id is None
