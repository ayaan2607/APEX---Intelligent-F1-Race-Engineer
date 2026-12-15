"""Training and registration of the pace model (M02) and the anomaly detector.

The detector is calibrated on the pace model's out-of-sample residuals, so both are
built by one run: ``pace`` vN and ``anomaly`` vM (whose configuration records N).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, select

from apex.core.clock import Clock
from apex.models import anomaly as anomaly_model
from apex.models import pace_training
from apex.models.anomaly import AnomalyConfig, AnomalyDetector, DetectorScale
from apex.models.pace_data import prepare_pace_laps
from apex.models.pace_training import PaceConfig, PacePredictor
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
from apex.models.tyre_training import file_sha256, training_data_sha256
from apex.storage.schema import event, race_control_message, session, session_result

Log = Callable[[str], None]
MLFLOW_EXPERIMENT = "apex-pace"


@dataclass(frozen=True, slots=True)
class PaceTrainResult:
    """Outcome of :func:`train_pace_model`."""

    pace_version: int
    anomaly_version: int
    created: bool
    report: dict[str, Any] | None


def load_pace_laps(
    processed_root: Path, seasons: tuple[int, ...]
) -> tuple[pl.DataFrame, dict[str, int]]:
    """Prepared pace laps of the given seasons from the feature store."""
    from apex.features.store import scan_lap_features

    prepared = prepare_pace_laps(scan_lap_features(processed_root, seasons))
    return prepared.laps, prepared.excluded


def load_retirements(engine: Engine, seasons: tuple[int, ...]) -> pl.DataFrame:
    """Race retirements of the seasons, classified by race-control messages.

    Returns:
        ``session_id``, ``driver_id``, ``car_number``, ``last_lap`` and ``cause``
        (:func:`apex.models.anomaly.classify_retirements`).
    """
    r, s, e, m = session_result, session, event, race_control_message
    with engine.connect() as conn:
        rows = conn.execute(
            select(r.c.session_id, r.c.driver_id, r.c.car_number, r.c.number_of_laps)
            .join(s, s.c.session_id == r.c.session_id)
            .join(e, e.c.event_id == s.c.event_id)
            .where(r.c.dnf.is_(True), s.c.session_type == "R", e.c.year.in_(seasons))
        ).all()
        ids = sorted({str(row.session_id) for row in rows})
        messages = conn.execute(
            select(m.c.session_id, m.c.lap_number, m.c.message).where(m.c.session_id.in_(ids))
        ).all()
    retirements = pl.DataFrame(
        [
            {
                "session_id": str(row.session_id),
                "driver_id": str(row.driver_id),
                "car_number": int(row.car_number),
                "last_lap": int(row.number_of_laps or 0),
            }
            for row in rows
        ],
        schema={
            "session_id": pl.String,
            "driver_id": pl.String,
            "car_number": pl.Int64,
            "last_lap": pl.Int64,
        },
    )
    message_frame = pl.DataFrame(
        [
            {"session_id": str(x.session_id), "lap_number": x.lap_number, "message": x.message}
            for x in messages
        ],
        schema={"session_id": pl.String, "lap_number": pl.Int64, "message": pl.String},
    )
    return anomaly_model.classify_retirements(retirements, message_frame)


def _flat(prefix: str, table: list[Mapping[str, Any]]) -> dict[str, float]:
    out = {}
    for row in table:
        for key in ("mae", "rmse", "bias", "calibration_error", "coverage_0.8", "coverage_0.95"):
            if row.get(key) is not None:
                out[f"{prefix}.{row['group']}.{key}"] = float(row[key])
    return out


def evaluate_all(
    laps: pl.DataFrame,
    retirements: pl.DataFrame | None,
    config: PaceConfig,
    anomaly_config: AnomalyConfig,
    log: Log = print,
) -> dict[str, Any]:
    """Pace evaluation and detector evaluation, as one report."""
    evaluation = pace_training.evaluate(laps, config, log)
    log("evaluating the anomaly detector")
    detector_report, _, _ = anomaly_model.evaluate_detector(
        evaluation.selection_scored,
        evaluation.test_laps,
        evaluation.forward_model.score,
        retirements,
        anomaly_config,
    )
    return {"pace": evaluation.report, "anomaly": detector_report}


def train_pace_model(
    engine: Engine,
    data_dir: Path,
    config: PaceConfig,
    anomaly_config: AnomalyConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> PaceTrainResult:
    """Evaluate, train and register the pace model and the anomaly detector.

    Nothing is built when the same settings, feature files and code version are
    already registered.
    """
    processed = data_dir / "processed"
    data_sha256, files = training_data_sha256(processed, config.seasons)
    combined = {"pace": config.to_dict(), "anomaly": anomaly_config.to_dict()}
    combined_sha256 = canonical_sha256(combined)
    existing = _existing(
        engine, pace_training.MODEL_NAME, combined_sha256, data_sha256, code_version
    )
    if existing is not None:
        detectors = [
            r
            for r in model_versions(engine, anomaly_model.MODEL_NAME)
            if r["config"].get("pace_version") == existing["version"]
        ]
        log(f"pace v{existing['version']} already built from this data and code")
        return PaceTrainResult(
            int(existing["version"]),
            int(detectors[-1]["version"]) if detectors else 0,
            False,
            None,
        )

    laps, excluded = load_pace_laps(processed, config.seasons)
    retirements = load_retirements(engine, config.seasons)
    report = evaluate_all(laps, retirements, config, anomaly_config, log)
    report["pace"]["data"]["excluded"] = excluded
    chosen_spec = report["pace"]["chosen_spec"]

    log("training the final pace model")
    predictor, oof = pace_training.train_final(laps, chosen_spec, config)
    pace_version = _next_version(engine, pace_training.MODEL_NAME)
    predictor.version = pace_version
    pace_dir = models_root(data_dir) / pace_training.MODEL_NAME / f"v{pace_version}"
    pace_artefact = predictor.save(pace_dir)
    evaluation_path = pace_dir / "evaluation.json"
    evaluation_path.write_text(
        json.dumps(report, sort_keys=True, indent=1, default=str) + "\n", encoding="utf-8"
    )

    scale = DetectorScale.fit(anomaly_model.lagged_errors(oof, anomaly_config))
    threshold = anomaly_model.choose_threshold(
        oof, scale, anomaly_config, anomaly_config.alarm_rates[0]
    )
    anomaly_version = _next_version(engine, anomaly_model.MODEL_NAME)
    detector = AnomalyDetector(anomaly_config, scale, threshold, pace_version)
    anomaly_dir = models_root(data_dir) / anomaly_model.MODEL_NAME / f"v{anomaly_version}"
    anomaly_dir.mkdir(parents=True, exist_ok=True)
    anomaly_artefact = anomaly_dir / "detector.json"
    anomaly_artefact.write_text(
        json.dumps(detector.to_dict(), sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )

    pace_run = anomaly_run = None
    if use_mlflow:
        pace_report = report["pace"]
        metrics = _flat("selection", pace_report["selection"][pace_report["chosen"]])
        metrics.update(_flat("forward", pace_report["forward"][pace_report["chosen"]]))
        pace_run = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"pace-v{pace_version}",
            params={"chosen": pace_report["chosen"], "config": config.to_dict()},
            metrics=metrics,
            artefacts=[pace_artefact, evaluation_path],
            tags={"code_version": code_version, "training_data_sha256": data_sha256},
            experiment_name=MLFLOW_EXPERIMENT,
        )
        anomaly_metrics = {}
        for point in report["anomaly"]["operating_points"]:
            rate = point["target_alarms_per_10h"]
            anomaly_metrics[f"rate{rate}.test_alarms_per_10h"] = point["test_alarms_per_10h"]
            for loss, summary in point["injection"].items():
                if summary["detection_rate"] is not None:
                    anomaly_metrics[f"rate{rate}.loss{loss}.detection_rate"] = summary[
                        "detection_rate"
                    ]
        anomaly_run = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"anomaly-v{anomaly_version}",
            params={"config": anomaly_config.to_dict(), "pace_version": pace_version},
            metrics=anomaly_metrics,
            artefacts=[anomaly_artefact],
            tags={"code_version": code_version, "training_data_sha256": data_sha256},
            experiment_name=MLFLOW_EXPERIMENT,
        )

    pace_report = report["pace"]
    _insert_version(
        engine,
        data_dir,
        name=pace_training.MODEL_NAME,
        version=pace_version,
        description=f"Next-lap time with a predictive distribution; {pace_report['chosen']}",
        spec=chosen_spec,
        config=combined,
        config_sha256=combined_sha256,
        data_sha256=data_sha256,
        files=files,
        rows=laps.height,
        metrics={
            "selection": pace_report["selection"][pace_report["chosen"]],
            "forward": pace_report["forward"],
            "unseen_circuits": pace_report["unseen_circuits"],
            "advantage": pace_report["advantage"],
        },
        artefact=pace_artefact,
        code_version=code_version,
        seed=config.seed,
        run_id=pace_run,
        clock=clock,
    )
    _insert_version(
        engine,
        data_dir,
        name=anomaly_model.MODEL_NAME,
        version=anomaly_version,
        description=(
            "CUSUM on lap times against the car's own lagged tyre-corrected pace; "
            f"threshold {threshold} on pace v{pace_version}"
        ),
        spec={"model": "lagged_cusum", "threshold": threshold},
        config={**anomaly_config.to_dict(), "pace_version": pace_version},
        config_sha256=canonical_sha256({**anomaly_config.to_dict(), "pace_version": pace_version}),
        data_sha256=data_sha256,
        files=files,
        rows=laps.height,
        metrics={
            "selection": [],
            "operating_points": report["anomaly"]["operating_points"],
        },
        artefact=anomaly_artefact,
        code_version=code_version,
        seed=anomaly_config.seed,
        run_id=anomaly_run,
        clock=clock,
    )
    log(f"registered pace v{pace_version} and anomaly v{anomaly_version}")
    return PaceTrainResult(pace_version, anomaly_version, True, report)


def _row(engine: Engine, name: str, version: int | None) -> Mapping[str, Any]:
    rows = model_versions(engine, name)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {name} model" + (f" v{version}" if version else ""))
    return rows[-1]


def _checked(data_dir: Path, row: Mapping[str, Any]) -> Path:
    path: Path = models_root(data_dir) / str(row["artefact_path"])
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of v{row['version']}")
    return path


def load_pace_model(engine: Engine, data_dir: Path, version: int | None = None) -> PacePredictor:
    """Load a registered pace model (latest by default), checking its file hash.

    Raises:
        LookupError: If no such version is registered.
        ValueError: If the artefact no longer matches its registered hash.
    """
    row = _row(engine, pace_training.MODEL_NAME, version)
    return PacePredictor.load(_checked(data_dir, row), version=int(row["version"]))


def load_detector(engine: Engine, data_dir: Path, version: int | None = None) -> AnomalyDetector:
    """Load a registered anomaly detector (latest by default), checking its file hash."""
    row = _row(engine, anomaly_model.MODEL_NAME, version)
    data = json.loads(_checked(data_dir, row).read_text(encoding="utf-8"))
    return AnomalyDetector.from_dict(data, version=int(row["version"]))


__all__ = [
    "MLFLOW_EXPERIMENT",
    "PaceTrainResult",
    "evaluate_all",
    "load_detector",
    "load_pace_laps",
    "load_pace_model",
    "load_retirements",
    "train_pace_model",
]
