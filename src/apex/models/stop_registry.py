"""Evaluation, registration and loading of the stop policy (decision X1).

The car-laps are built from the as-of feature store
(:func:`apex.models.stop_policy.stop_rows`); the model is registered without a
feature set, like the rival-response model.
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
from apex.models.stop_policy import StopPolicy, evaluate_stop_policy, stop_rows
from apex.models.tyre import canonical_sha256
from apex.models.tyre_training import file_sha256

Log = Callable[[str], None]
NAME = "stop_policy"
MLFLOW_EXPERIMENT = "apex-stop-policy"


@dataclass(frozen=True)
class StopPolicyConfig:
    """Seasons and folds of the stop-policy evaluation."""

    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    folds: int = 5
    l2: float = 1.0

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
            "l2": self.l2,
        }


def load_stop_rows(data_dir: Path, seasons: tuple[int, ...]) -> pl.DataFrame:
    """Car-laps of the dry races of the given seasons from the feature store."""
    features = (
        scan_lap_features(data_dir / "processed", seasons)
        .filter(pl.col("session_type") == "R")
        .collect()
    )
    return stop_rows(features)


def events_of(rows: pl.DataFrame, seasons: tuple[int, ...]) -> list[str]:
    """Races of the given seasons in ``rows``."""
    return sorted(e for e in rows["event_id"].unique().to_list() if int(e[:4]) in seasons)


@dataclass
class StopPolicyTrainResult:
    """Outcome of :func:`train_stop_policy`."""

    version: int
    created: bool
    report: dict[str, Any] | None


def train_stop_policy(
    engine: Engine,
    data_dir: Path,
    config: StopPolicyConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> StopPolicyTrainResult:
    """Evaluate, fit on every season and register the model unless registered."""
    rows = load_stop_rows(data_dir, config.seasons)
    data_sha = frame_sha256(rows)
    section = config.to_dict()
    config_sha = canonical_sha256(section)
    existing = _existing(engine, NAME, config_sha, data_sha, code_version)
    if existing is not None:
        log(f"{NAME} v{existing['version']} already built from this data and code")
        return StopPolicyTrainResult(int(existing["version"]), False, None)
    log(f"evaluating the stop policy on {rows.height} car-laps")
    report = evaluate_stop_policy(
        rows,
        events_of(rows, config.selection_seasons),
        events_of(rows, config.test_seasons),
        config.folds,
    )
    chosen = report["chosen"]
    model = StopPolicy(chosen, l2=config.l2).fit(rows)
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

    def short(table: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in table.items() if k not in ("reliability", "by_status")}

    metrics = {
        "headline": {
            "metric": "stop log loss",
            "cv": report["cv"][chosen]["log_loss"],
            "test": report["forward"].get(chosen, {}).get("log_loss"),
        },
        "cv": short(report["cv"][chosen]),
        "forward": short(report["forward"].get(chosen, {})),
        "rate_cv": short(report["cv"]["rate"]),
        "rate_forward": short(report["forward"].get("rate", {})),
    }
    run_id = None
    if use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{NAME}-v{version}",
            params={"kind": chosen, "config": section},
            metrics={f"cv_{k}": float(v) for k, v in short(report["cv"][chosen]).items()},
            artefacts=[artefact, evaluation],
            tags={"code_version": code_version, "training_data_sha256": data_sha},
            experiment_name=MLFLOW_EXPERIMENT,
        )
    _insert_version(
        engine,
        data_dir,
        name=NAME,
        version=version,
        description="P(a car pits on the next lap) and the compound it fits",
        spec={"kind": chosen},
        config=section,
        config_sha256=config_sha,
        data_sha256=data_sha,
        files=0,
        rows=rows.height,
        metrics=metrics,
        artefact=artefact,
        code_version=code_version,
        seed=0,
        run_id=run_id,
        clock=clock,
        feature_set=None,
    )
    log(f"registered {NAME} v{version}")
    return StopPolicyTrainResult(version, True, report)


def load_stop_policy(
    engine: Engine, data_dir: Path, version: int | None = None
) -> tuple[StopPolicy, int]:
    """Load a registered stop policy (and its version), checking its hash."""
    rows = model_versions(engine, NAME)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {NAME} model" + (f" v{version}" if version else ""))
    row = rows[-1]
    path = models_root(data_dir) / str(row["artefact_path"])
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of v{row['version']}")
    data = json.loads(path.read_text(encoding="utf-8"))["model"]
    return StopPolicy.from_dict(data), int(row["version"])


__all__ = [
    "NAME",
    "StopPolicyConfig",
    "StopPolicyTrainResult",
    "events_of",
    "load_stop_policy",
    "load_stop_rows",
    "train_stop_policy",
]
