"""Registration of the models the season check adapted (Milestone 21, decision N2).

The frozen rules of ``docs/models/season-check.md`` (section 2) decide what is registered:

1. A model's adapted way is registered only if its mean loss on the final races is not
   higher than the old model's.
2. Models the planner uses are registered only if the adapted planner was no worse: mean
   error of its position forecasts during the race at most :data:`FORECAST_TOLERANCE`
   higher, mean simulated points of its advice at most :data:`POINTS_TOLERANCE` lower.

A model that passes is fitted again on every race up to the end of the season, in the same
way as in the check, and saved in the format its loader reads. Models that do not pass keep
their registered version.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.models import anomaly as anomaly_model
from apex.models import pace_training
from apex.models.anomaly import AnomalyConfig, AnomalyDetector, DetectorScale
from apex.models.aux_registry import frame_sha256
from apex.models.pace_registry import load_pace_laps
from apex.models.pace_training import PaceConfig
from apex.models.practice import TyreReference
from apex.models.practice_registry import load_practice_model
from apex.models.registry import (
    _existing,
    _insert_version,
    _next_version,
    log_to_mlflow,
    mlflow_dir,
    model_versions,
    models_root,
)
from apex.models.season_check import PACE_SPEC, WAYS, Family, adapted_model, copied
from apex.models.tyre import canonical_sha256
from apex.models.tyre_training import FEATURE_SET, FEATURE_SET_VERSION, training_data_sha256

Log = Callable[[str], None]

FORECAST_TOLERANCE = 0.01
POINTS_TOLERANCE = 0.05
PLANNER = (
    "stop_policy",
    "response",
    "safety_car",
    "overtake",
    "pit_loss",
    "start",
    "practice_pace",
    "practice_wear",
)
SUPPORTED = ("pace", "safety_car", "start", "practice_wear")
MLFLOW_EXPERIMENT = "apex-season"


def planner_no_worse(strategy: Mapping[str, Any]) -> bool:
    """Rule 2 on the report of ``apex season strategy``."""
    forecast = strategy["forecast_difference"]
    points = strategy["decision_difference"]
    return bool(
        forecast["adapted"] <= forecast["old"] * (1.0 + FORECAST_TOLERANCE)
        and points["adapted"] >= points["old"] - POINTS_TOLERANCE
    )


def passing_ways(models: Mapping[str, Any], strategy: Mapping[str, Any]) -> dict[str, str]:
    """The models whose frozen adapted way is registered, with that way.

    Args:
        models: Report of ``apex season models`` on the final races.
        strategy: Report of ``apex season strategy`` on the same races.
    """
    planner = {k: v for k, v in models["ways"].items() if k in PLANNER}
    if strategy["ways"] != planner or strategy["events"] != models["events"]:
        raise ValueError("the two reports do not test the same design on the same races")
    planner_ok = planner_no_worse(strategy)
    out = {}
    for name, way in sorted(models["ways"].items()):
        if way == "old":
            continue
        found = models["families"][name]["ways"]
        if found[way]["loss"] > found["old"]["loss"]:
            continue
        if name in PLANNER and not planner_ok:
            continue
        out[name] = way
    return out


@dataclass(frozen=True)
class Run:
    """Where a registration comes from and where it is logged."""

    code_version: str
    clock: Clock
    use_mlflow: bool = True
    log: Log = print


@dataclass(frozen=True)
class Adaptation:
    """How one model was adapted, written into its registry row."""

    name: str
    way: str
    season: int
    until: str
    check: Mapping[str, Any]

    @property
    def copies(self) -> int:
        """How often each race of the new season counts."""
        return next(w for w in WAYS if w.name == self.way).copies or 1

    def config(self, **extra: Any) -> dict[str, Any]:
        """Registry ``config``: the way and the races it learned from."""
        return {
            "season_check": {
                "way": self.way,
                "season": self.season,
                "until": self.until,
                "copies": self.copies,
            },
            **extra,
        }

    def metrics(self) -> dict[str, Any]:
        """Registry ``metrics``: old against adapted on the final races of the check."""
        ways = self.check["ways"]
        return {
            "season_check": {
                "loss": self.check["loss"],
                "old": ways["old"],
                "adapted": ways[self.way],
                "baselines": self.check["baselines"],
            }
        }


def _flat(adaptation: Adaptation) -> dict[str, float]:
    ways = adaptation.check["ways"]
    out = {"old_loss": float(ways["old"]["loss"]), "loss": float(ways[adaptation.way]["loss"])}
    if (coverage := ways[adaptation.way].get("coverage_0.8")) is not None:
        out["coverage_0.8"] = float(coverage)
    return out


def _register_json(
    engine: Engine,
    data_dir: Path,
    adaptation: Adaptation,
    *,
    name: str,
    model: Mapping[str, Any],
    description: str,
    spec: Mapping[str, Any],
    config: Mapping[str, Any],
    data_sha256: str,
    rows: int,
    feature_set: tuple[str, int] | None,
    run: Run,
) -> int:
    """Save ``{"name", "version", "model"}`` as the next version of ``name``."""
    config_sha = canonical_sha256(dict(config))
    existing = _existing(engine, name, config_sha, data_sha256, run.code_version)
    if existing is not None:
        run.log(f"{name} v{existing['version']} already built from this data and code")
        return int(existing["version"])
    version = _next_version(engine, name)
    folder = models_root(data_dir) / name / f"v{version}"
    folder.mkdir(parents=True, exist_ok=True)
    artefact = folder / "model.json"
    payload = {"name": name, "version": version, "model": dict(model)}
    artefact.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n", "utf-8")
    run_id = None
    if run.use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{name}-v{version}",
            params={"spec": spec, "config": config},
            metrics=_flat(adaptation),
            artefacts=[artefact],
            tags={"code_version": run.code_version, "training_data_sha256": data_sha256},
            experiment_name=MLFLOW_EXPERIMENT,
        )
    _insert_version(
        engine,
        data_dir,
        name=name,
        version=version,
        description=description,
        spec=spec,
        config=config,
        config_sha256=config_sha,
        data_sha256=data_sha256,
        files=0,
        rows=rows,
        metrics=adaptation.metrics(),
        artefact=artefact,
        code_version=run.code_version,
        seed=0,
        run_id=run_id,
        clock=run.clock,
        feature_set=feature_set,
    )
    run.log(f"registered {name} v{version} ({adaptation.way})")
    return version


def _latest_spec(engine: Engine, name: str) -> dict[str, Any]:
    rows = model_versions(engine, name)
    if not rows:
        raise LookupError(f"no registered {name} model to adapt")
    return dict(rows[-1]["spec"])


def register_adapted(
    engine: Engine,
    data_dir: Path,
    families: Mapping[str, Family],
    ways: Mapping[str, str],
    checks: Mapping[str, Mapping[str, Any]],
    season: int,
    until: str,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> dict[str, int]:
    """Fit and register each model of ``ways`` on every race before ``until``.

    Args:
        engine: The database.
        data_dir: Data root (``models/`` and ``mlflow/`` are written).
        families: The data of the models, read up to the last race of the season.
        ways: Model name to adapted way (from :func:`passing_ways`).
        checks: Report of ``apex season models`` per model (written into the row).
        season: The new season.
        until: First event not to learn from, e.g. ``2026-24``.
        code_version: Git commit of the running code.
        clock: Clock for ``created_at``.
        use_mlflow: Log each run to the local MLflow store.
        log: Progress callback.

    Returns:
        Registry name to the version registered (or found already registered).
    """
    unknown = set(ways) - set(SUPPORTED)
    if unknown:
        raise ValueError(f"no registration for {sorted(unknown)}")
    out: dict[str, int] = {}
    common = Run(code_version, clock, use_mlflow, log)
    for name, way in sorted(ways.items()):
        adaptation = Adaptation(name, way, season, until, checks[name])
        if name == "pace":
            out["pace"] = register_pace(engine, data_dir, adaptation, common)
            continue
        family = families[name]
        model, events = adapted_model(family, way, season, until)
        if name == "safety_car":
            rows = family.rows.filter(pl.col("event_id").is_in(events))  # type: ignore[attr-defined]
            out[name] = _register_json(
                engine,
                data_dir,
                adaptation,
                name=name,
                model=model.to_dict(),
                description=f"P(safety car or VSC on a lap); {season} races counted "
                f"{adaptation.copies} times",
                spec={**_latest_spec(engine, name), "season_way": way},
                config=adaptation.config(),
                data_sha256=frame_sha256(rows),
                rows=rows.height,
                feature_set=(FEATURE_SET, FEATURE_SET_VERSION),
                run=common,
            )
        elif name == "start":
            table = family.table.filter(pl.col("event_id").is_in(events))  # type: ignore[attr-defined]
            out[name] = _register_json(
                engine,
                data_dir,
                adaptation,
                name=name,
                model=model.to_dict(),
                description=f"Lap-1 positions from the grid; {season} races counted "
                f"{adaptation.copies} times",
                spec={**_latest_spec(engine, name), "season_way": way},
                config=adaptation.config(),
                data_sha256=frame_sha256(table),
                rows=table.height,
                feature_set=None,
                run=common,
            )
        else:  # practice_wear: the registered pace prior with the adapted wear prior
            old = load_practice_model(engine, data_dir)
            data = family.data  # type: ignore[attr-defined]
            tyres = data.tyres.filter(pl.col("event_id").is_in(events))
            practice = type(old)(
                old.pace, model, TyreReference.from_tyres(tyres), old.run_band, old.run_plausible
            )
            out["practice"] = _register_json(
                engine,
                data_dir,
                adaptation,
                name="practice",
                model=practice.to_dict(),
                description=f"Race-day pace and tyre-wear priors; wear with {season} races "
                f"counted {adaptation.copies} times",
                spec={**_latest_spec(engine, "practice"), "season_way": {"wear": way}},
                config=adaptation.config(pace_from_version=_latest_version(engine, "practice")),
                data_sha256=frame_sha256(tyres),
                rows=tyres.height,
                feature_set=None,
                run=common,
            )
    return out


def _latest_version(engine: Engine, name: str) -> int:
    return int(model_versions(engine, name)[-1]["version"])


def register_pace(
    engine: Engine,
    data_dir: Path,
    adaptation: Adaptation,
    run: Run,
) -> int:
    """The pace model and its anomaly detector, with the new season's races copied.

    Copies of a race are separate races (as in the check) but are kept in one fold of the
    calibration, so that no copy of a held-out race is learned from.
    """
    spec = _latest_spec(engine, pace_training.MODEL_NAME)
    if spec != PACE_SPEC:
        raise ValueError(f"the registered pace model {spec} is not the one checked")
    seasons = tuple(range(2023, adaptation.season + 1))
    processed = data_dir / "processed"
    data_sha, files = training_data_sha256(processed, seasons)
    anomaly_config = AnomalyConfig()
    config = adaptation.config(pace={"spec": spec}, anomaly=anomaly_config.to_dict())
    config_sha = canonical_sha256(config)
    existing = _existing(engine, pace_training.MODEL_NAME, config_sha, data_sha, run.code_version)
    if existing is not None:
        run.log(f"pace v{existing['version']} already built from this data and code")
        return int(existing["version"])
    laps, _ = load_pace_laps(processed, seasons)
    laps = laps.with_columns(
        event_id=pl.col("session_id").str.slice(0, 7), fold_group=pl.col("session_id")
    ).filter(pl.col("event_id") < adaptation.until)
    seen = sorted(
        e for e in laps["event_id"].unique().to_list() if int(e[:4]) == adaptation.season
    )
    weighted = copied(
        laps, dict.fromkeys(seen, adaptation.copies), ("session_id", "group", "stint")
    )
    run.log(
        f"training pace on {weighted.height} laps ({len(seen)} races counted "
        f"{adaptation.copies} times)"
    )
    pace_config = PaceConfig(selection_seasons=seasons[:-2], test_seasons=seasons[-2:])
    predictor, oof = pace_training.train_final(weighted, spec, pace_config, by="fold_group")
    version = _next_version(engine, pace_training.MODEL_NAME)
    predictor.version = version
    predictor.trained_on = {
        **predictor.trained_on,
        "races": laps["session_id"].n_unique(),
        "laps": laps.height,
        "copies": {"season": adaptation.season, "times": adaptation.copies},
    }
    folder = models_root(data_dir) / pace_training.MODEL_NAME / f"v{version}"
    artefact = predictor.save(folder)

    scale = DetectorScale.fit(anomaly_model.lagged_errors(oof, anomaly_config))
    threshold = anomaly_model.choose_threshold(
        oof, scale, anomaly_config, anomaly_config.alarm_rates[0]
    )
    anomaly_version = _next_version(engine, anomaly_model.MODEL_NAME)
    detector = AnomalyDetector(anomaly_config, scale, threshold, version)
    anomaly_dir = models_root(data_dir) / anomaly_model.MODEL_NAME / f"v{anomaly_version}"
    anomaly_dir.mkdir(parents=True, exist_ok=True)
    anomaly_artefact = anomaly_dir / "detector.json"
    anomaly_artefact.write_text(
        json.dumps(detector.to_dict(), sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    pace_run = anomaly_run = None
    if run.use_mlflow:
        pace_run = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"pace-v{version}",
            params={"spec": spec, "config": config},
            metrics=_flat(adaptation),
            artefacts=[artefact],
            tags={"code_version": run.code_version, "training_data_sha256": data_sha},
            experiment_name=MLFLOW_EXPERIMENT,
        )
        anomaly_run = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"anomaly-v{anomaly_version}",
            params={"config": anomaly_config.to_dict(), "pace_version": version},
            metrics={"threshold": float(threshold)},
            artefacts=[anomaly_artefact],
            tags={"code_version": run.code_version, "training_data_sha256": data_sha},
            experiment_name=MLFLOW_EXPERIMENT,
        )
    _insert_version(
        engine,
        data_dir,
        name=pace_training.MODEL_NAME,
        version=version,
        description=f"Next-lap time; {spec['model']}, {adaptation.season} races counted "
        f"{adaptation.copies} times",
        spec=spec,
        config=config,
        config_sha256=config_sha,
        data_sha256=data_sha,
        files=files,
        rows=weighted.height,
        metrics=adaptation.metrics(),
        artefact=artefact,
        code_version=run.code_version,
        seed=pace_config.seed,
        run_id=pace_run,
        clock=run.clock,
    )
    anomaly_section = {**anomaly_config.to_dict(), "pace_version": version}
    _insert_version(
        engine,
        data_dir,
        name=anomaly_model.MODEL_NAME,
        version=anomaly_version,
        description=(
            "CUSUM on lap times against the car's own lagged tyre-corrected pace; "
            f"threshold {threshold} on pace v{version}"
        ),
        spec={"model": "lagged_cusum", "threshold": float(threshold)},
        config=anomaly_section,
        config_sha256=canonical_sha256(anomaly_section),
        data_sha256=data_sha,
        files=files,
        rows=oof.height,
        metrics={"threshold": float(threshold)},
        artefact=anomaly_artefact,
        code_version=run.code_version,
        seed=anomaly_config.seed,
        run_id=anomaly_run,
        clock=run.clock,
    )
    run.log(f"registered pace v{version} and anomaly v{anomaly_version}")
    return version


__all__ = [
    "FORECAST_TOLERANCE",
    "POINTS_TOLERANCE",
    "SUPPORTED",
    "Adaptation",
    "passing_ways",
    "planner_no_worse",
    "register_adapted",
    "register_pace",
]
