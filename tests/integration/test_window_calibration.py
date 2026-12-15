"""Registering and loading the window calibration (scratch database)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from apex.strategy import calibration_registry as registry
from tests.integration.test_openf1_ingest import _truncate_all
from tests.unit.models.test_window_calibration import scored

pytestmark = pytest.mark.integration


class _Clock:
    def now(self) -> datetime:
        return datetime(2026, 12, 15, 12, tzinfo=UTC)


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


def test_calibration_registers_once_and_reloads(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def scores(*_: Any) -> Any:
        return scored()

    monkeypatch.setattr(registry, "cross_season_scores", scores)
    with pytest.raises(LookupError, match="no registered window_calibration"):
        registry.load_window_calibration(engine, tmp_path)

    def train() -> registry.CalibrationTrainResult:
        return registry.train_window_calibration(
            engine,
            tmp_path,
            registry.CalibrationConfig(),
            "test",
            _Clock(),
            use_mlflow=False,
            log=lambda _: None,
        )

    first, second = train(), train()
    assert (first.version, first.created) == (1, True)
    assert (second.version, second.created) == (1, False)
    model, version = registry.load_window_calibration(engine, tmp_path)
    assert version == 1
    assert model == first.model

    artefact = tmp_path / "models" / registry.NAME / "v1" / "model.json"
    artefact.write_text(artefact.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match the registered hash"):
        registry.load_window_calibration(engine, tmp_path)
