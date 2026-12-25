"""Simulating one race with the registered models and storing the run (decision S7).

A run is stored as a ``strategy.scenario`` (the strategies, labelled ACTUAL when
they are the ones the cars really used, PREDICTED when assumed before the race,
HYPOTHETICAL for a what-if) and a ``strategy.simulation_run`` (engine and model
versions, seed, iterations, a hash of the full setup, the assumptions and the
per-car summary), so predicted, actual and hypothetical outcomes are never mixed.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, fields, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models import aux_data
from apex.models.aux_registry import load_aux_model
from apex.models.overtake import OvertakeModel
from apex.models.pit_loss import PitLossModel
from apex.models.practice_registry import (
    NAME as PRACTICE,
)
from apex.models.practice_registry import (
    PracticeConfig,
    build_practice_data,
    load_practice_model,
)
from apex.models.registry import model_versions
from apex.models.safety_car import SafetyCarModel, hazard_laps
from apex.models.start_registry import NAME as START
from apex.models.start_registry import load_start_model
from apex.models.tyre import canonical_sha256
from apex.simulation.engine import RaceSetup, SimulationResult, simulate, summarise
from apex.simulation.evaluation import (
    ModelBundle,
    RaceInputs,
    SimulationConfig,
    calibration_for,
    load_inputs,
    race_setup,
)
from apex.storage.schema import ScenarioKind, scenario, simulation_run

Log = Callable[[str], None]
ENGINE_VERSION = 3
"""2: a car in the pit lane no longer holds up the cars behind it (Milestone 13).
3: rivals react to a safety car or VSC on the lap it comes out when a simulation starts there
(Milestone 40)."""
FIRST_SEASON = 2023
"""First season with the lap timing the calibration needs (OpenF1)."""
PACE_SD_SCALE = 0.5
"""Car-pace spread factor chosen by ``apex simulate evaluate`` on 2023-2024 (decision S6)."""
KIND_OF_SETTING = {"actual": ScenarioKind.ACTUAL, "assumed": ScenarioKind.PREDICTED}


def setup_document(setup: RaceSetup) -> dict[str, Any]:
    """Everything that determines a simulation, as JSON-ready values."""
    out: dict[str, Any] = {}
    for item in fields(setup):
        value = getattr(setup, item.name)
        if item.name == "start":
            value = value.to_dict() if hasattr(value, "to_dict") else repr(value)
        elif item.name == "stop_curve" and value is not None:
            value = {
                "logit_sha256": hashlib.sha256(value.logit.tobytes()).hexdigest(),
                "covered": value.covered,
                "next_compound": value.next_compound.tolist(),
            }
        elif item.name == "cars":
            value = [asdict(car) for car in value]
        elif is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        out[item.name] = value
    return out


def _latest(engine: Engine, name: str) -> int:
    rows = model_versions(engine, name)
    if not rows:
        raise LookupError(f"no registered {name} model")
    return int(rows[-1]["version"])


def registered_bundle(
    engine: Engine,
    data_dir: Path,
    inputs: RaceInputs,
    seasons: Sequence[int],
    log: Log = print,
) -> ModelBundle:
    """The latest registered models plus a calibration on ``seasons``."""
    practice = load_practice_model(engine, data_dir)
    pit = load_aux_model(engine, data_dir, "pit_loss")
    hazard = load_aux_model(engine, data_dir, "safety_car")
    overtake = load_aux_model(engine, data_dir, "overtake")
    if not (
        isinstance(pit, PitLossModel)
        and isinstance(hazard, SafetyCarModel)
        and isinstance(overtake, OvertakeModel)
    ):  # pragma: no cover - the loaders return these types
        raise TypeError("unexpected auxiliary model types")
    start = load_start_model(engine, data_dir)
    log(f"calibrating on {list(seasons)}")
    laps = inputs.session_laps.filter(pl.col("season").is_in(list(seasons)))
    practice_data = build_practice_data(laps, PracticeConfig(seasons=tuple(seasons)))
    features = (
        scan_lap_features(data_dir / "processed", seasons)
        .filter(pl.col("session_type") == "R")
        .collect()
    )
    hazard_rows = hazard_laps(
        features,
        aux_data.load_laps(engine, seasons),
        aux_data.load_race_control(engine, seasons),
        aux_data.load_weather(engine, seasons),
    )
    calibration = calibration_for(inputs, practice_data.race_laps, hazard_rows, seasons)
    versions = {
        name: f"v{_latest(engine, name)}"
        for name in (PRACTICE, "pit_loss", "safety_car", "overtake", START)
    }
    versions["calibration"] = f"seasons {min(seasons)}-{max(seasons)}"
    return ModelBundle(practice, pit, hazard, overtake, start, calibration, versions)


@dataclass
class SimulationRun:
    """A stored run and its result."""

    simulation_run_id: uuid.UUID
    scenario_id: uuid.UUID
    kind: ScenarioKind
    setup: RaceSetup
    result: SimulationResult
    summary: list[dict[str, float | str]]
    assumptions: dict[str, Any]
    model_versions: dict[str, str]
    seconds: float


def store_run(
    engine: Engine,
    setup: RaceSetup,
    result: SimulationResult,
    kind: ScenarioKind,
    name: str,
    versions: dict[str, str],
    assumptions: dict[str, Any],
    code_version: str,
    started: datetime,
    finished: datetime,
) -> tuple[uuid.UUID, uuid.UUID, list[dict[str, float | str]]]:
    """Insert the scenario and the simulation run; return their ids and the summary."""
    scenario_id, run_id = uuid.uuid4(), uuid.uuid4()
    summary = summarise(result)
    strategies = {c.driver_id: [[s.lap, s.compound] for s in c.strategy] for c in setup.cars}
    with engine.begin() as conn:
        conn.execute(
            insert(scenario).values(
                scenario_id=scenario_id,
                event_id=setup.event_id,
                kind=kind.value,
                name=name,
                strategies=strategies,
                assumptions={"notes": list(setup.notes)},
                created_at=started,
            )
        )
        conn.execute(
            insert(simulation_run).values(
                simulation_run_id=run_id,
                scenario_id=scenario_id,
                engine_version=ENGINE_VERSION,
                model_versions=versions,
                seed=result.seed,
                iterations=int(result.position.shape[0]),
                deterministic=result.deterministic,
                setup_sha256=canonical_sha256(setup_document(setup)),
                assumptions=assumptions,
                summary={
                    "cars": summary,
                    "safety_cars_mean": float(result.sc_count.mean()),
                    "vscs_mean": float(result.vsc_count.mean()),
                },
                code_version=code_version,
                started_at=started,
                finished_at=finished,
            )
        )
    return run_id, scenario_id, summary


def simulate_event(
    engine: Engine,
    data_dir: Path,
    event_id: str,
    setting: str,
    iterations: int,
    seed: int,
    code_version: str,
    clock: Clock,
    deterministic: bool = False,
    pace_sd_scale: float = PACE_SD_SCALE,
    log: Log = print,
) -> SimulationRun:
    """Simulate one race with the registered models and store the run.

    The calibration uses the seasons before the event's season. The registered
    models may have been trained on seasons that include the event; the stored
    assumptions say so (``models_may_include_event``).
    """
    if setting not in KIND_OF_SETTING:
        raise ValueError(f"unknown strategy setting {setting!r}")
    season = int(event_id[:4])
    seasons = tuple(range(FIRST_SEASON, season))
    if not seasons:
        raise LookupError(f"no season before {season} to calibrate the simulator on")
    config = SimulationConfig(train_seasons=seasons, test_seasons=(season,))
    started = clock.now()
    log("loading race inputs")
    inputs = load_inputs(engine, data_dir, config)
    bundle = registered_bundle(engine, data_dir, inputs, seasons, log)
    setup = race_setup(engine, bundle, inputs, event_id, setting, pace_sd_scale=pace_sd_scale)
    log(f"simulating {event_id}: {len(setup.cars)} cars, {setup.laps} laps")
    begun = time.perf_counter()
    result = simulate(setup, 1 if deterministic else iterations, seed, deterministic)
    seconds = time.perf_counter() - begun
    kind = KIND_OF_SETTING[setting]
    assumptions = {
        "strategies": setting,
        "pace_sd_scale": pace_sd_scale,
        "calibration_seasons": list(seasons),
        "models_may_include_event": True,
        "dry_race": True,
        "notes": list(setup.notes),
    }
    run_id, scenario_id, summary = store_run(
        engine,
        setup,
        result,
        kind,
        f"{event_id} {setting} strategies",
        bundle.versions,
        assumptions,
        code_version,
        started,
        clock.now(),
    )
    return SimulationRun(
        run_id, scenario_id, kind, setup, result, summary, assumptions, bundle.versions, seconds
    )


__all__ = [
    "ENGINE_VERSION",
    "PACE_SD_SCALE",
    "SimulationRun",
    "registered_bundle",
    "setup_document",
    "simulate_event",
    "store_run",
]
