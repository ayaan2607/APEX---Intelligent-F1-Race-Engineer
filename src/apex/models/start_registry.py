"""Evaluation, registration and loading of the start model (decision S2).

The start model is built directly from the timing tables (grids, lap-1 order) and
the practice targets (season form), so it is registered without a feature set.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models import race_data as rd
from apex.models.aux_registry import frame_sha256
from apex.models.practice_registry import PracticeConfig, load_practice_data
from apex.models.registry import (
    _existing,
    _insert_version,
    _next_version,
    log_to_mlflow,
    mlflow_dir,
    model_versions,
    models_root,
)
from apex.models.start import StartModel, evaluate_start, start_table
from apex.models.tyre import canonical_sha256
from apex.models.tyre_training import file_sha256

Log = Callable[[str], None]
NAME = "start"
MLFLOW_EXPERIMENT = "apex-start"


@dataclass(frozen=True)
class StartConfig:
    """Seasons and folds of the start-model evaluation."""

    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    folds: int = 5
    seed: int = 7

    @property
    def seasons(self) -> tuple[int, ...]:
        """Every season the model reads."""
        return tuple(sorted(set(self.selection_seasons) | set(self.test_seasons)))

    def to_dict(self) -> dict[str, Any]:
        """Every setting (hashed into the registry row)."""
        return {
            "selection_seasons": list(self.selection_seasons),
            "test_seasons": list(self.test_seasons),
            "folds": self.folds,
            "seed": self.seed,
        }


@dataclass
class StartData:
    """One row per starter, plus the hash of the rows."""

    table: pl.DataFrame
    data_sha256: str


def load_start_data(engine: Engine, data_dir: Path, config: StartConfig) -> StartData:
    """Grids, lap-1 order and as-of form of the configured seasons."""
    grids = rd.load_grids(engine, config.seasons)
    lazy = scan_lap_features(data_dir / "processed", config.seasons)
    lap1 = rd.lap_one(lazy.filter(pl.col("lap") == 2).collect())
    form = load_practice_data(engine, PracticeConfig(seasons=config.seasons)).form
    table = start_table(grids, lap1, form)
    return StartData(table, frame_sha256(table))


def _events(table: pl.DataFrame, seasons: tuple[int, ...]) -> list[str]:
    prefixes = tuple(f"{s}-" for s in seasons)
    return sorted(e for e in table["event_id"].unique().to_list() if e.startswith(prefixes))


def evaluate_start_model(data: StartData, config: StartConfig) -> dict[str, Any]:
    """Grouped CV on the selection seasons and a forward test on the test seasons."""
    selection = _events(data.table, config.selection_seasons)
    test = _events(data.table, config.test_seasons)
    report = evaluate_start(data.table, selection, test, config.folds)
    report["data"] = {"rows": data.table.height, "selection": len(selection), "test": len(test)}
    return report


@dataclass
class StartTrainResult:
    """Outcome of :func:`train_start_model`."""

    version: int
    created: bool
    report: dict[str, Any] | None


def train_start_model(
    engine: Engine,
    data_dir: Path,
    config: StartConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> StartTrainResult:
    """Evaluate, fit on every season and register the start model unless registered."""
    data = load_start_data(engine, data_dir, config)
    section = config.to_dict()
    config_sha = canonical_sha256(section)
    existing = _existing(engine, NAME, config_sha, data.data_sha256, code_version)
    if existing is not None:
        log(f"{NAME} v{existing['version']} already built from this data and code")
        return StartTrainResult(int(existing["version"]), False, None)
    log("evaluating the start model")
    report = evaluate_start_model(data, config)
    model = StartModel(report["chosen"], seed=config.seed)
    model.fit(data.table)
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
    chosen = report["chosen"]
    metrics = {
        "headline": {
            "metric": "lap-1 RPS",
            "cv": report["cv"][chosen]["rps"],
            "test": report["forward"].get(chosen, {}).get("rps"),
        },
        "cv": report["cv"][chosen],
        "forward": {k: v for k, v in report["forward"].get(chosen, {}).items() if k != "races"},
        "grid_cv": report["cv"]["grid"],
    }
    flat = {f"cv_{k}": float(v) for k, v in report["cv"][chosen].items()}
    run_id = None
    if use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{NAME}-v{version}",
            params={"kind": chosen, "config": section},
            metrics=flat,
            artefacts=[artefact, evaluation],
            tags={"code_version": code_version, "training_data_sha256": data.data_sha256},
            experiment_name=MLFLOW_EXPERIMENT,
        )
    _insert_version(
        engine,
        data_dir,
        name=NAME,
        version=version,
        description="Lap-1 positions from the starting grid, plus lap-1 retirement chance",
        spec={"kind": chosen},
        config=section,
        config_sha256=config_sha,
        data_sha256=data.data_sha256,
        files=0,
        rows=data.table.height,
        metrics=metrics,
        artefact=artefact,
        code_version=code_version,
        seed=config.seed,
        run_id=run_id,
        clock=clock,
        feature_set=None,
    )
    log(f"registered {NAME} v{version}")
    return StartTrainResult(version, True, report)


def load_start_model(engine: Engine, data_dir: Path, version: int | None = None) -> StartModel:
    """Load a registered start model, checking its artefact hash."""
    rows = model_versions(engine, NAME)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {NAME} model" + (f" v{version}" if version else ""))
    row = rows[-1]
    path = models_root(data_dir) / str(row["artefact_path"])
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of v{row['version']}")
    return StartModel.from_dict(json.loads(path.read_text(encoding="utf-8"))["model"])


__all__ = [
    "NAME",
    "StartConfig",
    "StartData",
    "StartTrainResult",
    "evaluate_start_model",
    "load_start_data",
    "load_start_model",
    "train_start_model",
]
