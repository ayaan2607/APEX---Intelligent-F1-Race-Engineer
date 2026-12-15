"""Training, registration and loading of the window calibration (decision W8).

The training data are real undercuts scored by the backtest with every model
fitted on other seasons (:func:`apex.strategy.backtest.cross_season_scores`).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.models.aux_registry import frame_sha256
from apex.models.registry import (
    _existing,
    _insert_version,
    _next_version,
    log_to_mlflow,
    mlflow_dir,
    model_versions,
    models_root,
)
from apex.models.tyre import canonical_sha256
from apex.models.tyre_training import file_sha256
from apex.models.window_calibration import WindowCalibration, evaluate_calibration
from apex.strategy.backtest import cross_season_scores

Log = Callable[[str], None]
NAME = "window_calibration"
MLFLOW_EXPERIMENT = "apex-window-calibration"


@dataclass(frozen=True)
class CalibrationConfig:
    """Seasons and simulation settings of the calibration."""

    seasons: tuple[int, ...] = (2023, 2024)
    iterations: int = 500
    seed: int = 7
    l2: float = 1.0

    def to_dict(self) -> dict[str, Any]:
        """Every setting (hashed into the registry row)."""
        return {
            "seasons": list(self.seasons),
            "iterations": self.iterations,
            "seed": self.seed,
            "l2": self.l2,
        }


@dataclass
class CalibrationTrainResult:
    """Outcome of :func:`train_window_calibration`."""

    version: int
    created: bool
    report: dict[str, Any]
    model: WindowCalibration


def train_window_calibration(
    engine: Engine,
    data_dir: Path,
    config: CalibrationConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> CalibrationTrainResult:
    """Score, evaluate across seasons, fit on all of them and register."""
    scored = cross_season_scores(
        engine, data_dir, config.seasons, config.iterations, config.seed, log
    )
    report = evaluate_calibration(scored, config.l2)
    model = WindowCalibration(config.l2).fit(scored)
    data_sha = frame_sha256(scored)
    section = config.to_dict()
    config_sha = canonical_sha256(section)
    existing = _existing(engine, NAME, config_sha, data_sha, code_version)
    if existing is not None:
        log(f"{NAME} v{existing['version']} already built from this data and code")
        return CalibrationTrainResult(int(existing["version"]), False, report, model)
    version = _next_version(engine, NAME)
    folder = models_root(data_dir) / NAME / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    artefact = folder / "model.json"
    payload = {"name": NAME, "version": version, "model": model.to_dict()}
    artefact.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n", "utf-8")
    evaluation = folder / "evaluation.json"
    evaluation.write_text(
        json.dumps(report, sort_keys=True, indent=1, default=str) + "\n", "utf-8"
    )
    pooled = {
        name: {k: v for k, v in table.items() if k != "reliability"}
        for name, table in report["pooled"].items()
    }
    metrics = {
        "headline": {
            "metric": "undercut log loss",
            "cv": pooled["calibrated"]["log_loss"],
            "test": None,
        },
        "cv": pooled,
    }
    run_id = None
    if use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{NAME}-v{version}",
            params={"config": section},
            metrics={f"cv_{k}": float(v) for k, v in pooled["calibrated"].items()},
            artefacts=[artefact, evaluation],
            tags={"code_version": code_version, "training_data_sha256": data_sha},
            experiment_name=MLFLOW_EXPERIMENT,
        )
    _insert_version(
        engine,
        data_dir,
        name=NAME,
        version=version,
        description="Correction of simulated undercut probabilities from the gap",
        spec={"kind": "logistic", "terms": model.to_dict()["terms"]},
        config=section,
        config_sha256=config_sha,
        data_sha256=data_sha,
        files=0,
        rows=scored.height,
        metrics=metrics,
        artefact=artefact,
        code_version=code_version,
        seed=config.seed,
        run_id=run_id,
        clock=clock,
        feature_set=None,
    )
    log(f"registered {NAME} v{version}")
    return CalibrationTrainResult(version, True, report, model)


def load_window_calibration(
    engine: Engine, data_dir: Path, version: int | None = None
) -> tuple[WindowCalibration, int]:
    """Load a registered calibration (and its version), checking its hash."""
    rows = model_versions(engine, NAME)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {NAME}" + (f" v{version}" if version else ""))
    row = rows[-1]
    path = models_root(data_dir) / str(row["artefact_path"])
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of v{row['version']}")
    data = json.loads(path.read_text(encoding="utf-8"))["model"]
    return WindowCalibration.from_dict(data), int(row["version"])


__all__ = [
    "NAME",
    "CalibrationConfig",
    "CalibrationTrainResult",
    "load_window_calibration",
    "train_window_calibration",
]
