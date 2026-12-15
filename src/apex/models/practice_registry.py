"""Evaluation, training and registration of the practice model (Milestone 11).

One ``ml.model_version`` row named ``practice`` holds the race-pace prior, the
wear prior and the tyre reference used to correct practice long runs. Inputs are
the timing tables (no feature set): practice, qualifying and race laps of the dry
sessions of the configured seasons.

Validation (decision M5):

* pace: event-grouped CV on the selection seasons chooses the kind by MAE; one
  forward test on the test seasons; leave-one-circuit-out over all seasons;
* wear: leave-one-season-out and the forward test; the blend is kept unless it is
  worse than the circuit baseline in leave-one-season-out MAE. Each split also
  reports race stint forecasts (MAE of lap times) using the predicted wear.

Every split rebuilds the tyre reference from its training races only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine, select

from apex.core.clock import Clock
from apex.models import practice_data as pdata
from apex.models.aux_registry import frame_sha256
from apex.models.practice import (
    MIN_PRACTICE_WEAR_LAPS,
    PACE_KINDS,
    WEAR_KINDS,
    PacePrior,
    PracticeModel,
    TyreReference,
    WearPrior,
    form_for,
    pace_metrics,
    practice_pace,
    practice_wear,
    race_history,
    season_form,
    stint_forecast_mae,
    wear_table,
    weekend_table,
)
from apex.models.protocols import DriverPaceInputs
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
from apex.models.validation import grouped_folds
from apex.storage.schema import event, session

Log = Callable[[str], None]
NAME = "practice"
MLFLOW_EXPERIMENT = "apex-practice"
SESSION_TYPES = (*pdata.PRACTICE, "Q", "R")


@dataclass
class PracticeConfig:
    """Settings of one practice training run."""

    seasons: tuple[int, ...] = (2023, 2024, 2025)
    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    folds: int = 5
    pace_kinds: tuple[str, ...] = PACE_KINDS
    wear_kinds: tuple[str, ...] = WEAR_KINDS
    run_band: float = pdata.RUN_BAND
    run_plausible: float = pdata.PLAUSIBLE_RATIO
    seed: int = 7

    def to_dict(self) -> dict[str, Any]:
        """Every setting (hashed for the registry)."""
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}


@dataclass
class PracticeData:
    """Inputs of the practice model, built from dry sessions."""

    targets: pl.DataFrame
    tyres: pl.DataFrame
    race_laps: pl.DataFrame
    runs: pl.DataFrame
    short: pl.DataFrame
    quali: pl.DataFrame
    form: pl.DataFrame
    wet_sessions: list[str]
    data_sha256: str
    summary: dict[str, Any] = field(default_factory=dict)


def build_practice_data(laps: pl.DataFrame, config: PracticeConfig | None = None) -> PracticeData:
    """Targets and inputs from :func:`practice_data.load_session_laps` rows."""
    config = config or PracticeConfig()
    wet = pdata.wet_sessions(laps)
    dry = laps.filter(~pl.col("session_id").is_in(wet))
    race_laps = pdata.race_clean_laps(dry.filter(pl.col("session_type") == "R"))
    targets, tyres = pdata.race_targets(race_laps)
    practice = dry.filter(pl.col("session_type").is_in(pdata.PRACTICE))
    runs = pdata.long_runs(practice, config.run_band, config.run_plausible)
    summary = {
        "races": targets["event_id"].n_unique(),
        "drivers_races": targets.height,
        "wet_sessions": len(wet),
        "long_runs": runs.height,
        "long_runs_by_session": dict(
            runs.group_by("session_type").len().sort("session_type").rows()
        ),
    }
    return PracticeData(
        targets=targets,
        tyres=tyres,
        race_laps=race_laps,
        runs=runs,
        short=pdata.short_runs(practice),
        quali=pdata.qualifying_gaps(dry.filter(pl.col("session_type") == "Q")),
        form=season_form(targets),
        wet_sessions=wet,
        data_sha256=frame_sha256(laps.drop("tyre_age")),
        summary=summary,
    )


def load_practice_data(engine: Engine, config: PracticeConfig) -> PracticeData:
    """Load and build every input once."""
    laps = pdata.load_session_laps(engine, config.seasons, SESSION_TYPES)
    return build_practice_data(laps, config)


def _events(data: PracticeData, seasons: Sequence[int]) -> list[str]:
    return sorted(
        data.targets.filter(pl.col("season").is_in(list(seasons)))["event_id"].unique().to_list()
    )


def _table(data: PracticeData, train: Sequence[str]) -> pl.DataFrame:
    """Weekend table with long runs corrected by a reference from ``train`` races."""
    ref = TyreReference.from_tyres(data.tyres.filter(pl.col("event_id").is_in(list(train))))
    return weekend_table(
        data.targets, data.form, data.quali, practice_pace(data.runs, data.short, ref)
    )


def _pace_split(
    data: PracticeData, train: Sequence[str], test: Sequence[str], kinds: Sequence[str]
) -> dict[str, pl.DataFrame]:
    table = _table(data, train)
    out = {}
    for kind in kinds:
        model = PacePrior(kind)
        model.fit(table.filter(pl.col("event_id").is_in(list(train))))
        out[kind] = model.score(table.filter(pl.col("event_id").is_in(list(test))))
    return out


def _grouped_pace(
    data: PracticeData,
    events: Sequence[str],
    groups: Mapping[str, str],
    folds: int,
    kinds: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    keys = sorted(set(groups[e] for e in events))
    parts: dict[str, list[pl.DataFrame]] = {k: [] for k in kinds}
    for held_keys in grouped_folds(keys, min(folds, len(keys))):
        held = [e for e in events if groups[e] in held_keys]
        train = [e for e in events if groups[e] not in held_keys]
        for kind, scored in _pace_split(data, train, held, kinds).items():
            parts[kind].append(scored)
    return {k: pace_metrics(pl.concat(v)) for k, v in parts.items()}


def evaluate_pace(data: PracticeData, config: PracticeConfig) -> dict[str, Any]:
    """CV on the selection seasons, forward test, leave-one-circuit-out."""
    selection = _events(data, config.selection_seasons)
    test = _events(data, config.test_seasons)
    every = _events(data, config.seasons)
    circuits = dict(data.targets.select("event_id", "circuit_id").unique().iter_rows())
    cv = _grouped_pace(data, selection, {e: e for e in selection}, config.folds, config.pace_kinds)
    chosen = min(config.pace_kinds, key=lambda k: cv[k][0]["mae_s"])
    forward = {}
    if test:
        forward = {
            k: pace_metrics(v)
            for k, v in _pace_split(data, selection, test, config.pace_kinds).items()
        }
    unseen = _grouped_pace(data, every, circuits, config.folds, config.pace_kinds)
    return {"chosen": chosen, "cv": cv, "forward": forward, "unseen_circuits": unseen}


def _wear_split(
    data: PracticeData, train: Sequence[str], test: Sequence[str], kinds: Sequence[str]
) -> dict[str, dict[str, Any]]:
    history = data.tyres.filter(pl.col("event_id").is_in(list(train)))
    fuel = float(np.median(history["fuel"].to_numpy()))
    table = wear_table(data.tyres, data.runs, fuel)
    held = table.filter(pl.col("event_id").is_in(list(test)))
    race = data.race_laps.filter(pl.col("event_id").is_in(list(test)))
    out = {}
    for kind in kinds:
        model = WearPrior(kind)
        model.fit(history, table.filter(pl.col("event_id").is_in(list(train))))
        pred = model.predict(held)
        error = held["wear"].to_numpy() - pred
        per_compound = {}
        for compound in pdata.DRY:
            mask = (held["compound"] == compound).to_numpy()
            if mask.any():
                per_compound[compound] = {
                    "n": int(mask.sum()),
                    "mae": round(float(np.mean(np.abs(error[mask]))), 5),
                }
        wear = {
            (e, c): float(p)
            for (e, c), p in zip(
                held.select("event_id", "compound").iter_rows(), pred, strict=True
            )
        }
        out[kind] = {
            "n": held.height,
            "mae": round(float(np.mean(np.abs(error))), 5),
            "bias": round(float(np.mean(error)), 5),
            "with_practice": int(
                (held["practice_laps"].fill_null(0) >= MIN_PRACTICE_WEAR_LAPS).sum()
            ),
            "weight": round(model.weight, 4),
            "compounds": per_compound,
            "stints": stint_forecast_mae(race, wear, model.fuel),
        }
    return out


def evaluate_wear(data: PracticeData, config: PracticeConfig) -> dict[str, Any]:
    """Leave-one-season-out and the forward test of the wear priors."""
    loso = {}
    for season in config.seasons:
        held = _events(data, (season,))
        train = _events(data, [s for s in config.seasons if s != season])
        if held and train:
            loso[str(season)] = _wear_split(data, train, held, config.wear_kinds)
    forward = {}
    test = _events(data, config.test_seasons)
    if test:
        forward = _wear_split(
            data, _events(data, config.selection_seasons), test, config.wear_kinds
        )

    def mean(kind: str, key: str) -> float:
        values = [
            split[kind][key] if key == "mae" else split[kind]["stints"]["mae_s"]
            for split in loso.values()
        ]
        return round(float(np.mean(values)), 5) if values else float("nan")

    summary = {
        k: {"mae": mean(k, "mae"), "stint_mae_s": mean(k, "stints")} for k in config.wear_kinds
    }
    chosen = "blend" if "blend" in config.wear_kinds else config.wear_kinds[0]
    if (
        "circuit" in config.wear_kinds
        and loso
        and summary[chosen]["mae"] > summary["circuit"]["mae"]
    ):
        chosen = "circuit"
    return {"chosen": chosen, "leave_one_season_out": loso, "summary": summary, "forward": forward}


def evaluate_practice(
    data: PracticeData, config: PracticeConfig, log: Log = print
) -> dict[str, Any]:
    """Both evaluations."""
    log("evaluating the race-pace prior")
    pace = evaluate_pace(data, config)
    log("evaluating the wear prior")
    wear = evaluate_wear(data, config)
    return {"data": data.summary, "pace": pace, "wear": wear}


def fit_final(
    data: PracticeData, report: Mapping[str, Any], config: PracticeConfig | None = None
) -> tuple[PracticeModel, int]:
    """Fit the chosen kinds on every race; returns the model and its training rows."""
    every = sorted(data.targets["event_id"].unique().to_list())
    reference = TyreReference.from_tyres(data.tyres)
    table = _table(data, every)
    pace = PacePrior(str(report["pace"]["chosen"]))
    pace.fit(table)
    wear = WearPrior(str(report["wear"]["chosen"]))
    wear_rows = wear_table(data.tyres, data.runs, reference.fuel)
    wear.fit(data.tyres, wear_rows)
    config = config or PracticeConfig()
    model = PracticeModel(pace, wear, reference, config.run_band, config.run_plausible)
    return model, table.height + wear_rows.height


def _metrics(report: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, float]]:
    pace, wear = report["pace"], report["wear"]
    chosen = pace["chosen"]
    flat: dict[str, float] = {}
    for section in ("cv", "forward", "unseen_circuits"):
        for row in pace[section].get(chosen, []):
            for key in ("mae_s", "bias_s", "coverage_0.8", "coverage_0.95"):
                flat[f"pace.{section}.{row['group']}.{key}"] = float(row[key])
    for kind, row in wear["summary"].items():
        flat[f"wear.loso.{kind}.mae"] = float(row["mae"])
        flat[f"wear.loso.{kind}.stint_mae_s"] = float(row["stint_mae_s"])
    test = pace["forward"].get(chosen)
    registry = {
        "headline": {
            "metric": "pace MAE (s)",
            "cv": pace["cv"][chosen][0]["mae_s"],
            "test": test[0]["mae_s"] if test else None,
        },
        "pace": pace,
        "wear": wear,
    }
    return registry, flat


@dataclass(frozen=True, slots=True)
class PracticeTrainResult:
    """Outcome of :func:`train_practice_model`."""

    version: int
    created: bool
    report: dict[str, Any] | None


def train_practice_model(
    engine: Engine,
    data_dir: Path,
    config: PracticeConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> PracticeTrainResult:
    """Evaluate, fit and register the practice model unless already registered."""
    data = load_practice_data(engine, config)
    section = config.to_dict()
    config_sha = canonical_sha256(section)
    existing = _existing(engine, NAME, config_sha, data.data_sha256, code_version)
    if existing is not None:
        log(f"{NAME} v{existing['version']} already built from this data and code")
        return PracticeTrainResult(int(existing["version"]), False, None)
    report = evaluate_practice(data, config, log)
    model, rows = fit_final(data, report, config)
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
    registry_metrics, flat = _metrics(report)
    spec = {"pace": report["pace"]["chosen"], "wear": report["wear"]["chosen"]}
    run_id = None
    if use_mlflow:
        run_id = log_to_mlflow(
            mlflow_dir(data_dir),
            run_name=f"{NAME}-v{version}",
            params={"spec": spec, "config": section},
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
        description="Race-day pace and tyre-wear priors from practice, qualifying and form",
        spec=spec,
        config=section,
        config_sha256=config_sha,
        data_sha256=data.data_sha256,
        files=0,
        rows=rows,
        metrics=registry_metrics,
        artefact=artefact,
        code_version=code_version,
        seed=config.seed,
        run_id=run_id,
        clock=clock,
        feature_set=None,
    )
    log(f"registered {NAME} v{version}")
    return PracticeTrainResult(version, True, report)


def load_practice_model(
    engine: Engine, data_dir: Path, version: int | None = None
) -> PracticeModel:
    """Load a registered practice model, checking its artefact hash."""
    rows = model_versions(engine, NAME)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {NAME} model" + (f" v{version}" if version else ""))
    row = rows[-1]
    path = models_root(data_dir) / str(row["artefact_path"])
    if file_sha256(path) != row["artefact_sha256"]:
        raise ValueError(f"{path} does not match the registered hash of v{row['version']}")
    return PracticeModel.from_dict(json.loads(path.read_text(encoding="utf-8"))["model"])


@dataclass(frozen=True, slots=True)
class WeekendInputs:
    """Everything known before one race, as the model's inputs."""

    event_id: str
    circuit_id: str
    drivers: tuple[DriverPaceInputs, ...]
    practice_wear: dict[str, tuple[float, int]]
    wet_sessions: tuple[str, ...]  # this weekend's sessions left out as wet


def weekend_inputs(engine: Engine, event_id: str, model: PracticeModel) -> WeekendInputs:
    """Inputs for ``event_id`` from sessions that start before its race.

    Form uses races of this and the previous season that started before this race;
    practice and qualifying come from this weekend's dry sessions.

    Raises:
        LookupError: If the event has no race session or no qualifying laps.
    """
    s, e = session, event
    with engine.connect() as conn:
        found = conn.execute(
            select(e.c.year, e.c.circuit_id, s.c.start_utc)
            .join(s, s.c.event_id == e.c.event_id)
            .where(e.c.event_id == event_id, s.c.session_type == "R")
        ).first()
    if found is None:
        raise LookupError(f"event {event_id} has no race session")
    year, circuit_id, race_start = int(found[0]), str(found[1]), found[2]
    laps = pdata.load_session_laps(engine, (year - 1, year), SESSION_TYPES)
    before = laps.filter(pl.col("session_start") < pl.lit(race_start))
    wet = pdata.wet_sessions(before)
    dry = before.filter(~pl.col("session_id").is_in(wet))
    history_laps = pdata.race_clean_laps(dry.filter(pl.col("session_type") == "R"))
    targets, _ = (
        pdata.race_targets(history_laps) if history_laps.height else (pl.DataFrame(), None)
    )
    history = race_history(targets) if targets.height else {}
    weekend = dry.filter(pl.col("event_id") == event_id)
    entries_frame = (
        weekend.filter(pl.col("session_type").is_in(("Q", *pdata.PRACTICE)))
        .select("driver_id", "team_id")
        .unique("driver_id")
        .sort("driver_id")
    )
    if entries_frame.height == 0:
        raise LookupError(
            f"event {event_id} has no dry practice or qualifying laps before the race"
        )
    entries = [(str(d), t) for d, t in entries_frame.iter_rows()]
    form = form_for(history, entries)
    quali = dict(
        pdata.qualifying_gaps(weekend.filter(pl.col("session_type") == "Q"))
        .select("driver_id", "rel_quali")
        .iter_rows()
    )
    practice = weekend.filter(pl.col("session_type").is_in(pdata.PRACTICE))
    runs = pdata.long_runs(practice, model.run_band, model.run_plausible)
    pace = practice_pace(runs, pdata.short_runs(practice), model.reference)
    longrun = {
        d: (lr, n) for d, lr, n in pace.select("driver_id", "longrun", "longrun_laps").iter_rows()
    }
    drivers = tuple(
        DriverPaceInputs(
            driver_id=d,
            form=form[d][0],
            quali=None if quali.get(d) is None else 100.0 * float(quali[d]),
            longrun=longrun.get(d, (None, 0))[0],
            longrun_laps=int(longrun.get(d, (None, 0))[1] or 0),
        )
        for d, _ in entries
    )
    wear = practice_wear(runs, model.wear.fuel)
    practice_by_compound = {
        str(c): (float(w), int(n))
        for _, c, w, n in wear.select(
            "event_id", "compound", "practice_wear", "practice_laps"
        ).iter_rows()
    }
    own_wet = tuple(w for w in wet if w.startswith(f"{event_id}-"))
    return WeekendInputs(event_id, str(circuit_id), drivers, practice_by_compound, own_wet)


__all__ = [
    "MLFLOW_EXPERIMENT",
    "NAME",
    "PracticeConfig",
    "PracticeData",
    "PracticeTrainResult",
    "WeekendInputs",
    "build_practice_data",
    "evaluate_pace",
    "evaluate_practice",
    "evaluate_wear",
    "fit_final",
    "load_practice_data",
    "load_practice_model",
    "train_practice_model",
    "weekend_inputs",
]
