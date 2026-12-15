"""Pit windows of one car through a race, with the registered models (decision W7).

For each lap in a range, the race is rebuilt as it stood at the end of that lap
(:func:`apex.simulation.snapshot.snapshot_from_features`). Only what was known
then is used: the cars' plans are the circuit's usual plan, not their real
stops. Every window is stored in ``strategy.pit_window`` with the model and
engine versions, the simulation settings and the cutoff time of its inputs.

Replay and live mode will produce the same snapshots from the race-state engine;
the evaluation itself is shared.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models import aux_data
from apex.models.pace_registry import load_pace_laps
from apex.models.pit_loss import lane_spread
from apex.models.race_pace import RacePace
from apex.models.response import ResponseModel
from apex.models.response_registry import NAME as RESPONSE
from apex.models.response_registry import load_response_model
from apex.models.window_calibration import WindowCalibration
from apex.simulation.evaluation import ModelBundle, RaceInputs, SimulationConfig, load_inputs
from apex.simulation.runs import ENGINE_VERSION, FIRST_SEASON, registered_bundle
from apex.simulation.setup import plan_for
from apex.simulation.snapshot import (
    RaceSnapshot,
    mid_race_setup,
    remaining_plan,
    snapshot_from_features,
)
from apex.storage.schema import pit_window
from apex.strategy.calibration_registry import NAME as CALIBRATION
from apex.strategy.calibration_registry import load_window_calibration
from apex.strategy.pit_window import UNDERCUT, PitWindow, PitWindowEvaluator, WindowConfig

Log = Callable[[str], None]
WINDOW_ENGINE_VERSION = 3
"""2: undercut probabilities are corrected by the registered window calibration.
3: cars in the pit lane at the snapshot have their stop counted."""


@dataclass
class WindowContext:
    """The models a race's windows are evaluated with."""

    bundle: ModelBundle
    inputs: RaceInputs
    pace: RacePace
    response: ResponseModel | None
    stop_spread: tuple[float, float]
    versions: dict[str, str]
    seasons: tuple[int, ...]
    calibration: WindowCalibration | None = None


def window_context(engine: Engine, data_dir: Path, season: int, log: Log = print) -> WindowContext:
    """Registered models, plus pace, calibration and stop spread from earlier seasons."""
    seasons = tuple(range(FIRST_SEASON, season))
    if not seasons:
        raise LookupError(f"no season before {season} to calibrate on")
    config = SimulationConfig(train_seasons=seasons, test_seasons=(season,))
    log("loading race inputs and the registered models")
    inputs = load_inputs(engine, data_dir, config)
    bundle = registered_bundle(engine, data_dir, inputs, seasons, log)
    log("fitting the tyre curve and pace window")
    laps, _ = load_pace_laps(data_dir / "processed", seasons)
    pace = RacePace.fit(laps)
    versions = dict(bundle.versions)
    versions["race_pace"] = f"fitted on {min(seasons)}-{max(seasons)}"
    try:
        response, version = load_response_model(engine, data_dir)
        versions[RESPONSE] = f"v{version}"
    except LookupError:
        response = None
        versions[RESPONSE] = "none registered: rivals stay on their plans"
        log("no registered response model: rivals are assumed to stay on their plans")
    try:
        calibration, version = load_window_calibration(engine, data_dir)
        versions[CALIBRATION] = f"v{version}"
    except LookupError:
        calibration = None
        versions[CALIBRATION] = "none registered: probabilities are uncorrected"
        log("no registered window calibration: undercut probabilities are uncorrected")
    spread = lane_spread(aux_data.load_pit_stops(engine, seasons))
    return WindowContext(bundle, inputs, pace, response, spread, versions, seasons, calibration)


def total_laps(ctx: WindowContext, event_id: str, circuit_id: str) -> int:
    """Race distance: the result when known, else the circuit's usual distance."""
    rows = ctx.inputs.results.filter(pl.col("event_id") == event_id)["race_laps"].drop_nulls()
    if rows.len():
        return int(rows.max())  # type: ignore[arg-type]
    return ctx.bundle.calibration.race_laps.get(circuit_id, 57)


def evaluator_at(
    ctx: WindowContext,
    snapshot: RaceSnapshot,
    pace_laps: pl.DataFrame,
    config: WindowConfig,
) -> PitWindowEvaluator:
    """The evaluator for the race at the end of ``snapshot.lap`` (assumed plans)."""
    calibration = ctx.bundle.calibration
    fractions = calibration.strategies.get(snapshot.circuit_id, calibration.default_strategy)
    plan = plan_for(fractions, snapshot.total_laps)
    plans = {
        c.driver_id: remaining_plan(c, plan, snapshot.lap, snapshot.total_laps)
        for c in snapshot.cars
    }
    laps = pace_laps.filter(pl.col("lap") <= snapshot.lap)
    setup = mid_race_setup(
        snapshot,
        ctx.pace,
        ctx.pace.current(laps),
        plans,
        calibration,
        ctx.bundle.pit,
        ctx.bundle.hazard,
        ctx.bundle.overtake.pass_curve(snapshot.circuit_id),
        ctx.bundle.start,
        stop_spread=ctx.stop_spread,
    )
    return PitWindowEvaluator(setup, ctx.response, config, ctx.calibration)


@dataclass
class LapWindows:
    """The windows of the focus car at the end of one lap."""

    snapshot: RaceSnapshot
    windows: list[PitWindow]
    skipped: str | None = None


def race_windows(
    ctx: WindowContext,
    data_dir: Path,
    event_id: str,
    driver_id: str,
    laps: Sequence[int] | None,
    config: WindowConfig,
    log: Log = print,
) -> list[LapWindows]:
    """The focus car's windows at the end of each lap (default: every racing lap)."""
    season = int(event_id[:4])
    session = f"{event_id}-R"
    rows = (
        scan_lap_features(data_dir / "processed", (season,))
        .filter(pl.col("session_id") == session)
        .collect()
    )
    if rows.is_empty():
        raise LookupError(f"no feature rows for {session}")
    circuit = str(rows["circuit_id"][0])
    total = total_laps(ctx, event_id, circuit)
    pace_laps, _ = load_pace_laps(data_dir / "processed", (season,))
    pace_laps = pace_laps.filter(pl.col("session_id") == session)
    out = []
    for lap in laps or range(3, total - 2):
        try:
            snapshot = snapshot_from_features(rows, lap, total)
            snapshot.car(driver_id)
        except LookupError as error:
            out.append(
                LapWindows(RaceSnapshot(session, circuit, lap, total, "", 0, ()), [], str(error))
            )
            continue
        if snapshot.track_status != "green":
            out.append(LapWindows(snapshot, [], f"track status {snapshot.track_status}"))
            continue
        evaluator = evaluator_at(ctx, snapshot, pace_laps, config)
        out.append(LapWindows(snapshot, evaluator.windows(driver_id)))
        log(f"lap {lap}: {len(out[-1].windows)} windows")
    return out


def _option(window: PitWindow) -> dict[str, Any]:
    """The strongest lap's numbers (all null when there is no window)."""
    best = window.best
    return {
        "expected_gain_s": best.expected_gain_s if best else None,
        "p_gain": best.p_gain if best else None,
        "traffic_risk": best.traffic_risk if best else None,
        "response_probability": best.response_probability if best else None,
        "response_risk": best.response_risk if best else None,
    }


def store_windows(
    engine: Engine,
    event_id: str,
    found: Sequence[LapWindows],
    ctx: WindowContext,
    config: WindowConfig,
    code_version: str,
    clock: Clock,
) -> int:
    """Insert every window; return how many were stored."""
    now = clock.now()
    rows = []
    for lap in found:
        cutoff = lap.snapshot.cutoff_utc
        if cutoff is None:
            continue
        for window in lap.windows:
            rows.append(
                {
                    "pit_window_id": uuid.uuid4(),
                    "event_id": event_id,
                    "lap": window.lap,
                    "focus_driver_id": window.focus,
                    "rival_driver_id": window.rival,
                    "kind": window.kind,
                    "gap_s": window.gap_s,
                    "earliest_lap": window.earliest,
                    "strongest_lap": window.strongest,
                    "latest_lap": window.latest,
                    "rival_plan_lap": window.rival_plan_lap,
                    **_option(window),
                    "options": [asdict(o) for o in window.options],
                    "model_versions": ctx.versions,
                    "engine_version": ENGINE_VERSION,
                    "iterations": config.iterations,
                    "seed": config.seed,
                    "assumptions": {
                        "window_engine_version": WINDOW_ENGINE_VERSION,
                        "config": asdict(config),
                        "plans": "circuit's usual plan (real stops not used)",
                        "calibration_seasons": list(ctx.seasons),
                        "stop_spread_s": list(ctx.stop_spread),
                        "p_gain_calibrated": ctx.calibration is not None
                        and window.kind == UNDERCUT,
                        "models_may_include_event": True,
                        "green_flag_only": True,
                        "notes": list(window.notes) + list(lap.snapshot.notes),
                    },
                    "cutoff_utc": cutoff,
                    "code_version": code_version,
                    "created_at": now,
                }
            )
    if rows:
        with engine.begin() as conn:
            conn.execute(insert(pit_window), rows)
    return len(rows)


__all__ = [
    "WINDOW_ENGINE_VERSION",
    "LapWindows",
    "WindowContext",
    "evaluator_at",
    "race_windows",
    "store_windows",
    "total_laps",
    "window_context",
]
