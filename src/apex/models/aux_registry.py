"""Evaluation, training and registration of the auxiliary models (Milestone 10).

One run builds four ``ml.model_version`` rows, each skipped when the same
configuration, data and code is already registered:

* ``pit_loss``: timing tables 2018-2025 (no feature set);
* ``safety_car``: lap feature set plus race-control messages and weather, 2023-2025;
* ``overtake``: lap feature set, dry races 2023-2025;
* ``weather``: weather samples 2023-2025 (no feature set).

Selection rules (decision A5): pit loss picks the recency weight by
leave-one-season-out MAE on seasons before the test season; overtaking picks by
race-grouped CV log loss on the selection seasons; the safety-car hazard and the
weather models keep the declared candidate unless leave-one-season-out says it is
worse than its baseline (three seasons are too few for a separate selection set).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models import aux_data
from apex.models.overtake import OvertakeModel, battle_pairs, evaluate_overtake, tyre_frame
from apex.models.pace_data import prepare_pace_laps
from apex.models.pit_loss import (
    PitLossModel,
    evaluate_pit_loss,
    neutral_kinds,
    stop_losses,
    with_neutral_kind,
)
from apex.models.registry import (
    _existing,
    _insert_version,
    _next_version,
    checked_artefact,
    log_to_mlflow,
    mlflow_dir,
    model_versions,
    models_root,
)
from apex.models.safety_car import SafetyCarModel, evaluate_safety_car, hazard_laps
from apex.models.tyre import canonical_sha256
from apex.models.tyre_training import (
    FEATURE_SET,
    FEATURE_SET_VERSION,
    training_data_sha256,
)
from apex.models.weather import WeatherModel, evaluate_weather, weather_origins

Log = Callable[[str], None]
MLFLOW_EXPERIMENT = "apex-auxiliary"
NAMES = ("pit_loss", "safety_car", "overtake", "weather")
TIMING_ONLY = ("pit_loss", "weather")


def _default_pit_specs() -> dict[str, dict[str, Any]]:
    return {
        "global": {"kind": "global"},
        "circuit_r0.5": {"kind": "circuit", "recency": 0.5},
        "circuit_r0.7": {"kind": "circuit", "recency": 0.7},
        "circuit_r1.0": {"kind": "circuit", "recency": 1.0},
    }


def _default_hazard_specs() -> dict[str, dict[str, Any]]:
    return {"constant": {"kind": "constant"}, "logistic": {"kind": "logistic"}}


def _default_overtake_specs() -> dict[str, dict[str, Any]]:
    return {
        "circuit": {"kind": "circuit"},
        "logistic": {"kind": "logistic", "close": False},
        "logistic_close": {"kind": "logistic", "close": True},
    }


@dataclass(frozen=True)
class AuxConfig:
    """Settings of one auxiliary training run."""

    pit_seasons: tuple[int, ...] = (2018, 2019, 2020, 2021, 2022, 2023, 2024, 2025)
    seasons: tuple[int, ...] = (2023, 2024, 2025)
    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    folds: int = 5
    pit_specs: dict[str, dict[str, Any]] = field(default_factory=_default_pit_specs)
    safety_car_specs: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "constant": {"kind": "constant"},
            "logistic": {"kind": "logistic"},
        }
    )
    overtake_specs: dict[str, dict[str, Any]] = field(default_factory=_default_overtake_specs)
    temp_kinds: tuple[str, ...] = ("persistence", "trend")
    rain_kinds: tuple[str, ...] = ("climatology", "markov", "logistic")
    seed: int = 7

    def section(self, name: str) -> dict[str, Any]:
        """The settings that affect model ``name`` (hashed for the registry)."""
        common = {"test_seasons": list(self.test_seasons), "seed": self.seed}
        if name == "pit_loss":
            return {**common, "seasons": list(self.pit_seasons), "specs": self.pit_specs}
        if name == "safety_car":
            return {**common, "seasons": list(self.seasons), "specs": self.safety_car_specs}
        if name == "overtake":
            return {
                **common,
                "seasons": list(self.seasons),
                "selection_seasons": list(self.selection_seasons),
                "folds": self.folds,
                "specs": self.overtake_specs,
            }
        if name == "weather":
            return {
                **common,
                "seasons": list(self.seasons),
                "temp_kinds": list(self.temp_kinds),
                "rain_kinds": list(self.rain_kinds),
            }
        raise ValueError(f"unknown auxiliary model {name!r}")

    def to_dict(self) -> dict[str, Any]:
        """Every setting."""
        return asdict(self)


def frame_sha256(frame: pl.DataFrame) -> str:
    """Content hash of a frame (rows sorted, CSV encoding)."""
    ordered = frame.sort(frame.columns, nulls_last=True)
    return hashlib.sha256(ordered.write_csv().encode("utf-8")).hexdigest()


@dataclass
class AuxData:
    """Inputs of the four models and their content hashes."""

    stops: pl.DataFrame
    stops_excluded: dict[str, int]
    hazard: pl.DataFrame
    pace_laps: pl.DataFrame
    features: pl.DataFrame
    weather_rows: pl.DataFrame
    hashes: dict[str, tuple[str, int]]

    def before(self, event_id: str) -> AuxData:
        """Only the races before ``event_id`` (the hashes still name the whole data)."""
        earlier = pl.col("session_id").str.slice(0, 7) < event_id
        return replace(
            self,
            stops=self.stops.filter(earlier),
            hazard=self.hazard.filter(earlier),
            pace_laps=self.pace_laps.filter(earlier),
            features=self.features.filter(earlier),
            weather_rows=self.weather_rows.filter(earlier),
        )


def load_aux_data(engine: Engine, data_dir: Path, config: AuxConfig) -> AuxData:
    """Load every input once."""
    processed = data_dir / "processed"
    all_laps = aux_data.load_laps(engine, config.pit_seasons)
    pits = aux_data.load_pit_stops(engine, config.pit_seasons)
    stops, excluded = stop_losses(all_laps, pits)
    messages = aux_data.load_race_control(engine, config.seasons)
    weather = aux_data.load_weather(engine, config.seasons)
    lazy = scan_lap_features(processed, config.seasons)
    features = lazy.filter(pl.col("session_type") == "R").collect()
    kinds = neutral_kinds(features)
    stops = with_neutral_kind(stops, kinds)
    recent_laps = all_laps.filter(pl.col("season").is_in(list(config.seasons)))
    hazard = hazard_laps(features, recent_laps, messages, weather)
    pace_laps = prepare_pace_laps(lazy).laps
    feature_sha, files = training_data_sha256(processed, config.seasons)
    timing = {
        "laps": frame_sha256(all_laps),
        "pit_stops": frame_sha256(pits),
        "neutral_kinds": frame_sha256(kinds),
    }
    hashes = {
        "pit_loss": (canonical_sha256(timing), 0),
        "safety_car": (
            canonical_sha256(
                {
                    "features": feature_sha,
                    "laps": frame_sha256(recent_laps),
                    "race_control": frame_sha256(messages),
                    "weather": frame_sha256(weather),
                }
            ),
            files,
        ),
        "overtake": (feature_sha, files),
        "weather": (canonical_sha256({"weather": frame_sha256(weather)}), 0),
    }
    return AuxData(
        stops=stops,
        stops_excluded=excluded,
        hazard=hazard,
        pace_laps=pace_laps,
        features=features,
        weather_rows=weather_origins(weather),
        hashes=hashes,
    )


def _mean_mae(table: Mapping[str, Mapping[str, Any]]) -> float:
    return float(np.mean([row["mae"] for row in table.values()]))


def _mean_log_loss(table: Mapping[str, Mapping[str, Any]]) -> float:
    return float(np.mean([row["all"]["log_loss"] for row in table.values()]))


def _overall(rows: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    return next(row for row in rows if row["group"] == "all")


def _overall_mae(rows: list[Mapping[str, Any]]) -> float | None:
    return float(_overall(rows)["mae"]) if rows else None


def evaluate_pit(data: AuxData, config: AuxConfig) -> dict[str, Any]:
    """Pit-loss evaluation and choice of specification."""
    selection = data.stops.filter(~pl.col("season").is_in(list(config.test_seasons)))
    selection_scores: dict[str, float | None] = {}
    for name, spec in config.pit_specs.items():
        if spec.get("kind") == "global":
            continue
        loso = evaluate_pit_loss(selection, (), spec)["leave_one_season_out"]
        selection_scores[name] = _overall(loso)["mae"] if loso else None
    scored = {n: v for n, v in selection_scores.items() if v is not None}
    # With fewer than two selection seasons nothing can be compared: keep the first.
    chosen = min(scored, key=lambda n: scored[n]) if scored else next(iter(selection_scores))
    results = {
        name: evaluate_pit_loss(data.stops, config.test_seasons, spec)
        for name, spec in config.pit_specs.items()
        if spec.get("kind") == "global" or name == chosen
    }
    return {
        "data": {
            "stops": data.stops.height,
            "by_condition": dict(data.stops.group_by("condition").len().iter_rows()),
            "excluded": data.stops_excluded,
        },
        "selection_loso_mae": selection_scores,
        "chosen": chosen,
        "chosen_spec": config.pit_specs[chosen],
        "results": results,
    }


def evaluate_hazard(data: AuxData, config: AuxConfig) -> dict[str, Any]:
    """Safety-car evaluation; the candidate is kept unless it loses to the baseline."""
    report = evaluate_safety_car(data.hazard, config.safety_car_specs)
    losses = {n: m["per_lap"]["all"]["log_loss"] for n, m in report["models"].items()}
    candidates = [n for n, s in config.safety_car_specs.items() if s.get("kind") != "constant"]
    baseline = next(n for n, s in config.safety_car_specs.items() if s.get("kind") == "constant")
    best = min(candidates, key=lambda n: losses[n])
    report["chosen"] = best if losses[best] < losses[baseline] else baseline
    report["chosen_spec"] = config.safety_car_specs[report["chosen"]]
    return report


def evaluate_passes(data: AuxData, config: AuxConfig) -> dict[str, Any]:
    """Overtaking evaluation (race-grouped CV, forward, unseen circuits)."""
    return evaluate_overtake(
        data.pace_laps,
        data.features,
        config.overtake_specs,
        config.selection_seasons,
        config.test_seasons,
        config.folds,
    )


def evaluate_station(data: AuxData, config: AuxConfig) -> dict[str, Any]:
    """Weather evaluation; temperature by mean MAE, rain by mean log loss (LOSO)."""
    report = evaluate_weather(
        data.weather_rows, config.temp_kinds, config.rain_kinds, config.test_seasons
    )
    loso_t = report["temperature"]["leave_one_season_out"]
    loso_r = report["rain"]["leave_one_season_out"]
    report["chosen"] = {
        "temp_kind": min(loso_t, key=lambda k: _mean_mae(loso_t[k])),
        "rain_kind": min(loso_r, key=lambda k: _mean_log_loss(loso_r[k])),
    }
    return report


EVALUATORS: dict[str, Callable[[AuxData, AuxConfig], dict[str, Any]]] = {
    "pit_loss": evaluate_pit,
    "safety_car": evaluate_hazard,
    "overtake": evaluate_passes,
    "weather": evaluate_station,
}


def evaluate_aux(data: AuxData, config: AuxConfig, log: Log = print) -> dict[str, Any]:
    """Evaluate all four models."""
    out = {}
    for name in NAMES:
        log(f"evaluating {name}")
        out[name] = EVALUATORS[name](data, config)
    return out


Model = PitLossModel | SafetyCarModel | OvertakeModel | WeatherModel


def fit_final(name: str, data: AuxData, report: Mapping[str, Any]) -> tuple[Model, int]:
    """Fit the chosen specification on all seasons; returns the model and row count."""
    if name == "pit_loss":
        pit = PitLossModel(**report["chosen_spec"])
        pit.fit(data.stops)
        return pit, data.stops.height
    if name == "safety_car":
        hazard = SafetyCarModel(**report["chosen_spec"])
        hazard.fit(data.hazard)
        return hazard, int(data.hazard["at_risk"].sum())
    if name == "overtake":
        pairs = battle_pairs(tyre_frame(data.pace_laps, data.pace_laps), data.features)
        passes = OvertakeModel(**report["chosen_spec"])
        passes.fit(pairs)
        return passes, pairs.height
    if name == "weather":
        station = WeatherModel(**report["chosen"])
        station.fit(data.weather_rows)
        return station, data.weather_rows.height
    raise ValueError(f"unknown auxiliary model {name!r}")


def _metrics(name: str, report: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, float]]:
    """Registry metrics and flat MLflow metrics of one model."""
    flat: dict[str, float] = {}
    if name == "pit_loss":
        chosen = report["results"][report["chosen"]]
        for section in ("forward", "leave_one_season_out"):
            for row in chosen[section]:
                for key in ("mae", "bias", "coverage_0.8", "coverage_0.95"):
                    flat[f"{section}.{row['group']}.{key}"] = float(row[key])
        registry = {
            "headline": {
                "metric": "MAE (s)",
                "cv": _overall_mae(chosen["leave_one_season_out"]),
                "test": _overall_mae(chosen["forward"]),
            },
            "selection": chosen["leave_one_season_out"],
            "forward": chosen["forward"],
            "baseline": report["results"]["global"],
        }
        return registry, flat
    if name == "safety_car":
        model = report["models"][report["chosen"]]
        for group, row in model["per_lap"].items():
            flat[f"per_lap.{group}.log_loss"] = float(row["log_loss"])
            flat[f"per_lap.{group}.brier"] = float(row["brier"])
        headline = {"metric": "log loss/lap", "cv": model["per_lap"]["all"]["log_loss"]}
        registry = {
            "headline": headline,
            "models": report["models"],
            "data": report["data"],
        }
        return registry, flat
    if name == "overtake":
        for section in ("selection", "forward", "unseen_circuits"):
            for group, row in report[section][report["chosen"]].items():
                for key in ("log_loss", "brier", "average_precision", "roc_auc"):
                    if row.get(key) is not None:
                        flat[f"{section}.{group}.{key}"] = float(row[key])
        registry = {
            "headline": {
                "metric": "log loss",
                "cv": report["selection"][report["chosen"]]["all"]["log_loss"],
                "test": report["forward"][report["chosen"]]["all"]["log_loss"],
            },
            "cv": report["selection"],
            "forward": report["forward"],
            "unseen_circuits": report["unseen_circuits"],
        }
        return registry, flat
    chosen = report["chosen"]
    for section, table in report["temperature"].items():
        for horizon, row in table[chosen["temp_kind"]].items():
            flat[f"temp.{section}.h{horizon}.mae"] = float(row["mae"])
    for section, table in report["rain"].items():
        for horizon, row in table[chosen["rain_kind"]].items():
            flat[f"rain.{section}.h{horizon}.log_loss"] = float(row["all"]["log_loss"])
    temperature = report["temperature"]
    last = str(max(int(h) for h in temperature["forward"][chosen["temp_kind"]]))
    return {
        "headline": {
            "metric": f"temp MAE {last}min",
            "cv": temperature["leave_one_season_out"][chosen["temp_kind"]][last]["mae"],
            "test": temperature["forward"][chosen["temp_kind"]][last]["mae"],
        },
        "temperature": temperature,
        "rain": report["rain"],
    }, flat


def _spec(name: str, report: Mapping[str, Any]) -> dict[str, Any]:
    if name == "weather":
        return {"model": "station", **report["chosen"]}
    return {"model": name, **report["chosen_spec"]}


DESCRIPTIONS = {
    "pit_loss": "Race time lost by a pit stop, per circuit, green or neutralised",
    "safety_car": "Per-lap probability of a safety car or virtual safety car",
    "overtake": "Probability that a car within 3 s passes the car ahead on the lap",
    "weather": "Track temperature and rain at the circuit 5-30 minutes ahead",
}


@dataclass(frozen=True, slots=True)
class AuxTrainResult:
    """Outcome of :func:`train_aux_models`: version per model and whether it is new."""

    versions: dict[str, int]
    created: dict[str, bool]
    reports: dict[str, Any]


def train_aux_models(
    engine: Engine,
    data_dir: Path,
    config: AuxConfig,
    code_version: str,
    clock: Clock,
    use_mlflow: bool = True,
    log: Log = print,
) -> AuxTrainResult:
    """Evaluate, fit and register each auxiliary model not already registered."""
    data = load_aux_data(engine, data_dir, config)
    versions: dict[str, int] = {}
    created: dict[str, bool] = {}
    reports: dict[str, Any] = {}
    for name in NAMES:
        section = config.section(name)
        config_sha = canonical_sha256(section)
        data_sha, files = data.hashes[name]
        existing = _existing(engine, name, config_sha, data_sha, code_version)
        if existing is not None:
            log(f"{name} v{existing['version']} already built from this data and code")
            versions[name], created[name] = int(existing["version"]), False
            continue
        log(f"evaluating {name}")
        report = EVALUATORS[name](data, config)
        model, rows = fit_final(name, data, report)
        version = _next_version(engine, name)
        folder = models_root(data_dir) / name / f"v{version}"
        folder.mkdir(parents=True, exist_ok=True)
        artefact = folder / "model.json"
        payload = {"name": name, "version": version, "model": model.to_dict()}
        artefact.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n", "utf-8")
        evaluation = folder / "evaluation.json"
        evaluation.write_text(
            json.dumps(report, sort_keys=True, indent=1, default=str) + "\n", "utf-8"
        )
        registry_metrics, flat = _metrics(name, report)
        run_id = None
        if use_mlflow:
            run_id = log_to_mlflow(
                mlflow_dir(data_dir),
                run_name=f"{name}-v{version}",
                params={"spec": _spec(name, report), "config": section},
                metrics=flat,
                artefacts=[artefact, evaluation],
                tags={"code_version": code_version, "training_data_sha256": data_sha},
                experiment_name=MLFLOW_EXPERIMENT,
            )
        _insert_version(
            engine,
            data_dir,
            name=name,
            version=version,
            description=DESCRIPTIONS[name],
            spec=_spec(name, report),
            config=section,
            config_sha256=config_sha,
            data_sha256=data_sha,
            files=files,
            rows=rows,
            metrics=registry_metrics,
            artefact=artefact,
            code_version=code_version,
            seed=config.seed,
            run_id=run_id,
            clock=clock,
            feature_set=None
            if name in ("pit_loss", "weather")
            else (FEATURE_SET, FEATURE_SET_VERSION),
        )
        log(f"registered {name} v{version}")
        versions[name], created[name], reports[name] = version, True, report
    return AuxTrainResult(versions, created, reports)


LOADERS: dict[str, Callable[[Mapping[str, Any]], Model]] = {
    "pit_loss": PitLossModel.from_dict,
    "safety_car": SafetyCarModel.from_dict,
    "overtake": OvertakeModel.from_dict,
    "weather": WeatherModel.from_dict,
}


def load_aux_model(engine: Engine, data_dir: Path, name: str, version: int | None = None) -> Model:
    """Load a registered auxiliary model, checking its artefact hash."""
    if name not in LOADERS:
        raise ValueError(f"unknown auxiliary model {name!r}")
    rows = model_versions(engine, name)
    if version is not None:
        rows = [r for r in rows if r["version"] == version]
    if not rows:
        raise LookupError(f"no registered {name} model" + (f" v{version}" if version else ""))
    row = rows[-1]
    path = checked_artefact(data_dir, row)
    payload = json.loads(path.read_text(encoding="utf-8"))
    return LOADERS[name](payload["model"])


__all__ = [
    "MLFLOW_EXPERIMENT",
    "NAMES",
    "AuxConfig",
    "AuxData",
    "AuxTrainResult",
    "evaluate_aux",
    "fit_final",
    "frame_sha256",
    "load_aux_data",
    "load_aux_model",
    "train_aux_models",
]
