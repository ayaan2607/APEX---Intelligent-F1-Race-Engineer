"""Model registry: saved artefacts, ``ml.model_version`` rows and MLflow runs.

``ml.model_version`` is the source of truth for which model versions exist and what
they were built from; MLflow (a local store under the data directory) keeps the
runs for browsing and comparison and is referenced by run id.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, func, insert, select, update

from apex.core.clock import Clock
from apex.models.tyre_training import (
    FEATURE_SET,
    FEATURE_SET_VERSION,
    MODEL_NAME,
    TyreConfig,
    TyreModel,
    evaluate,
    file_sha256,
    load_laps,
    train_final,
    training_data_sha256,
)
from apex.storage.schema import model_version

MLFLOW_EXPERIMENT = "apex-tyre"


@dataclass(frozen=True, slots=True)
class TrainResult:
    """Outcome of ``train_tyre_model``."""

    version: int
    created: bool
    artefact: Path
    report: dict[str, Any] | None
    mlflow_run_id: str | None


def models_root(data_dir: Path) -> Path:
    """Root of saved model artefacts."""
    return data_dir / "models"


COMPANION_FILES = ("booster.joblib",)
"""Files a loader reads beside ``model.json``; the registry hashes them too."""


def companion_sha256(artefact: Path) -> dict[str, str] | None:
    """Hashes of the companion files saved beside an artefact (None if there are none)."""
    found = {
        name: file_sha256(artefact.parent / name)
        for name in COMPANION_FILES
        if (artefact.parent / name).exists()
    }
    return found or None


def checked_artefact(data_dir: Path, row: Mapping[str, Any]) -> Path:
    """Path of a registered artefact, after checking it and its companion files.

    Raises:
        ValueError: If the artefact or a companion file does not match its registered
            hash, a recorded companion file is missing, or a companion file is present
            that the registry does not cover.
    """
    path: Path = models_root(data_dir) / str(row["artefact_path"])
    label = f"{row['model_name']} v{row['version']}"
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of {label}")
    recorded: Mapping[str, str] = row.get("companion_sha256") or {}
    for name in COMPANION_FILES:
        companion = path.parent / name
        if name not in recorded:
            if companion.exists():
                raise ValueError(
                    f"{companion} is not covered by the registered hashes of {label}; "
                    "run `apex models record-hashes`"
                )
            continue
        if not companion.exists():
            raise ValueError(f"{companion} is missing; it is registered with {label}")
        if file_sha256(companion) != recorded[name]:
            raise ValueError(f"{companion} does not match the registered hash of {label}")
    return path


def record_companion_hashes(
    engine: Engine, data_dir: Path
) -> list[tuple[str, int, dict[str, str]]]:
    """Record the companion-file hashes of versions registered without them.

    Only rows with no recorded hashes are filled, and only when their artefact still
    matches its registered hash; a recorded hash is never replaced. The files are
    trusted as they are now: nothing older exists to compare them with.

    Returns:
        ``(model name, version, hashes)`` for each row filled.
    """
    filled: list[tuple[str, int, dict[str, str]]] = []
    with engine.begin() as conn:
        rows = conn.execute(
            select(model_version).where(model_version.c.companion_sha256.is_(None))
        ).mappings()
        for row in list(rows):
            path = models_root(data_dir) / str(row["artefact_path"])
            if not path.exists():
                continue
            hashes = companion_sha256(path)
            if hashes is None:
                continue
            if file_sha256(path) != row["artefact_sha256"]:
                raise ValueError(
                    f"{path} does not match the registered hash of "
                    f"{row['model_name']} v{row['version']}"
                )
            conn.execute(
                update(model_version)
                .where(
                    model_version.c.model_name == row["model_name"],
                    model_version.c.version == row["version"],
                )
                .values(companion_sha256=hashes)
            )
            filled.append((str(row["model_name"]), int(row["version"]), hashes))
    return filled


def mlflow_dir(data_dir: Path) -> Path:
    """Local MLflow store."""
    return data_dir / "mlflow"


def _existing(
    engine: Engine, name: str, config_sha256: str, data_sha256: str, code_version: str
) -> Mapping[str, Any] | None:
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(model_version).where(
                    model_version.c.model_name == name,
                    model_version.c.config_sha256 == config_sha256,
                    model_version.c.training_data_sha256 == data_sha256,
                    model_version.c.code_version == code_version,
                )
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


def _next_version(engine: Engine, name: str) -> int:
    with engine.connect() as conn:
        current: int | None = conn.execute(
            select(func.max(model_version.c.version)).where(model_version.c.model_name == name)
        ).scalar_one()
    return int(current or 0) + 1


def _flat_metrics(report: Mapping[str, Any]) -> dict[str, float]:
    chosen = report["chosen"]
    out: dict[str, float] = {}
    for section in ("selection", "forward", "unseen_circuits"):
        table = report[section].get(chosen, [])
        for row in table:
            for key in ("mae", "rmse", "bias", "coverage_0.8", "coverage_0.95"):
                if row.get(key) is not None:
                    out[f"{section}.{row['bucket']}.{key}".replace("+", "plus")] = float(row[key])
    return out


def log_to_mlflow(
    store: Path,
    run_name: str,
    params: Mapping[str, Any],
    metrics: Mapping[str, float],
    artefacts: list[Path],
    tags: Mapping[str, str],
    experiment_name: str = MLFLOW_EXPERIMENT,
) -> str:
    """Log one run to the local MLflow store and return its run id."""
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    import mlflow

    store.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{(store / 'mlflow.db').resolve().as_posix()}")
    experiment = mlflow.get_experiment_by_name(experiment_name)
    if experiment is None:
        experiment_id = mlflow.create_experiment(
            experiment_name, artifact_location=(store / "artifacts").resolve().as_uri()
        )
    else:
        experiment_id = experiment.experiment_id
    with mlflow.start_run(experiment_id=experiment_id, run_name=run_name) as run:
        mlflow.log_params({k: json.dumps(v, default=str)[:500] for k, v in params.items()})
        mlflow.log_metrics(dict(metrics))
        mlflow.set_tags(dict(tags))
        for path in artefacts:
            mlflow.log_artifact(str(path))
        return str(run.info.run_id)


def _insert_version(
    engine: Engine,
    data_dir: Path,
    *,
    name: str,
    version: int,
    description: str,
    spec: Mapping[str, Any],
    config: Mapping[str, Any],
    config_sha256: str,
    data_sha256: str,
    files: int,
    rows: int,
    metrics: Mapping[str, Any],
    artefact: Path,
    code_version: str,
    seed: int,
    run_id: str | None,
    clock: Clock,
    feature_set: tuple[str, int] | None = (FEATURE_SET, FEATURE_SET_VERSION),
) -> None:
    """Insert one ``ml.model_version`` row (``feature_set`` None: built from timing tables)."""
    with engine.begin() as conn:
        conn.execute(
            insert(model_version).values(
                model_name=name,
                version=version,
                description=description,
                spec=dict(spec),
                config=dict(config),
                config_sha256=config_sha256,
                feature_set=feature_set[0] if feature_set else None,
                feature_set_version=feature_set[1] if feature_set else None,
                training_data_sha256=data_sha256,
                training_files=files,
                training_rows=rows,
                metrics=dict(metrics),
                artefact_path=artefact.relative_to(models_root(data_dir)).as_posix(),
                artefact_sha256=file_sha256(artefact),
                companion_sha256=companion_sha256(artefact),
                code_version=code_version,
                seed=seed,
                mlflow_run_id=run_id,
                created_at=clock.now(),
            )
        )


def train_tyre_model(
    engine: Engine,
    data_dir: Path,
    config: TyreConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Callable[[str], None] = print,
) -> TrainResult:
    """Evaluate, select, train and register the tyre model.

    Nothing is built when the same configuration, feature files and code version
    are already registered.

    Args:
        engine: Database engine.
        data_dir: Data root (``processed/`` is read, ``models/`` and ``mlflow/``
            written).
        config: Settings.
        code_version: Git commit of the running code.
        clock: Clock for ``created_at``.
        use_mlflow: Log the run to the local MLflow store.
        log: Progress callback.

    Returns:
        The registered (or existing) version.
    """
    processed = data_dir / "processed"
    data_sha256, files = training_data_sha256(processed, config.seasons)
    existing = _existing(engine, MODEL_NAME, config.sha256(), data_sha256, code_version)
    if existing is not None:
        log(f"{MODEL_NAME} v{existing['version']} already built from this data and code")
        return TrainResult(
            version=int(existing["version"]),
            created=False,
            artefact=models_root(data_dir) / existing["artefact_path"],
            report=None,
            mlflow_run_id=existing["mlflow_run_id"],
        )

    laps, excluded = load_laps(processed, config.seasons)
    report = evaluate(laps, config, log)
    report["data"]["excluded"] = excluded
    model = train_final(laps, report["chosen_spec"], config)
    version = _next_version(engine, MODEL_NAME)
    directory = models_root(data_dir) / MODEL_NAME / f"v{version}"
    artefact = model.save(directory)
    evaluation = directory / "evaluation.json"
    evaluation.write_text(json.dumps(report, sort_keys=True, indent=1) + "\n", encoding="utf-8")

    run_id = None
    if use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{MODEL_NAME}-v{version}",
            params={"chosen": report["chosen"], "config": config.to_dict()},
            metrics=_flat_metrics(report),
            artefacts=[artefact, evaluation],
            tags={"code_version": code_version, "training_data_sha256": data_sha256},
        )
    _insert_version(
        engine,
        data_dir,
        name=MODEL_NAME,
        version=version,
        description=(
            "Lap-time change over a stint from tyre age, fuel and track, "
            f"warm-up, temperature and traffic; {report['chosen']}"
        ),
        spec=report["chosen_spec"],
        config=config.to_dict(),
        config_sha256=config.sha256(),
        data_sha256=data_sha256,
        files=files,
        rows=laps.height,
        metrics={
            "selection": report["selection"][report["chosen"]],
            "forward": report["forward"],
            "unseen_circuits": report["unseen_circuits"],
        },
        artefact=artefact,
        code_version=code_version,
        seed=config.seed,
        run_id=run_id,
        clock=clock,
    )
    log(f"registered {MODEL_NAME} v{version}: {artefact}")
    return TrainResult(version, True, artefact, report, run_id)


def model_versions(engine: Engine, name: str | None = None) -> list[dict[str, Any]]:
    """Registered versions, newest last."""
    query = select(model_version).order_by(model_version.c.model_name, model_version.c.version)
    if name is not None:
        query = query.where(model_version.c.model_name == name)
    with engine.connect() as conn:
        return [dict(r) for r in conn.execute(query).mappings()]


def load_tyre_model(engine: Engine, data_dir: Path, version: int | None = None) -> TyreModel:
    """Load a registered tyre model (latest by default), checking its file hash.

    Raises:
        LookupError: If no such version is registered.
        ValueError: If the artefact no longer matches its registered hash.
    """
    rows = model_versions(engine, MODEL_NAME)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(
            f"no registered {MODEL_NAME} model" + (f" v{version}" if version else "")
        )
    row = rows[-1]
    return TyreModel.load(checked_artefact(data_dir, row), version=int(row["version"]))


def format_model_versions(rows: list[dict[str, Any]]) -> str:
    """A readable table of registered versions."""
    if not rows:
        return "no registered models"

    def overall(table: list[dict[str, Any]]) -> Any:
        return next((m["mae"] for m in table if m.get("bucket", m.get("group")) == "all"), None)

    baselines = ("flat", "global", "persistence", "tyre_persistence")
    lines = [
        "model       ver  created (UTC)     training rows  metric           CV      test  spec"
    ]
    for r in rows:
        metrics = r["metrics"]
        chosen = json.dumps(r["spec"], sort_keys=True)
        if "headline" in metrics:
            headline = metrics["headline"]
            name, cv, fwd = headline["metric"], headline.get("cv"), headline.get("test")
        elif isinstance(metrics.get("cv"), dict) and "rps" in metrics["cv"]:
            # Start model v1 (registered before it recorded a headline).
            name, cv, fwd = "lap-1 RPS", metrics["cv"]["rps"], metrics["forward"].get("rps")
        else:
            name = "MAE (s)"
            cv = overall(metrics.get("selection", []))
            forward = metrics.get("forward", {})
            label = next(iter(k for k in forward if not k.startswith(baselines)), None)
            fwd = overall(forward[label]) if label else None
        lines.append(
            f"{r['model_name']:<10} {r['version']:>4}  {r['created_at']:%Y-%m-%d %H:%M}  "
            f"{r['training_rows']:>13}  {name:<15} {_cell(cv):>6}  {_cell(fwd):>8}  {chosen}"
        )
    return "\n".join(lines)


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    return f"{value:.4g}" if isinstance(value, float) else str(value)


__all__ = [
    "MLFLOW_EXPERIMENT",
    "TrainResult",
    "format_model_versions",
    "load_tyre_model",
    "log_to_mlflow",
    "mlflow_dir",
    "model_versions",
    "models_root",
    "train_tyre_model",
]
