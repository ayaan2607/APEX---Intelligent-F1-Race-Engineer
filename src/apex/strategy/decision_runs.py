"""Pit decisions of one car through a race, with the registered models (decision X6).

For each lap the race is rebuilt as it stood at the end of that lap, only from what
was known then. Rivals follow the registered stop policy. Each decision is stored in
``strategy.strategy_evaluation`` with its alternatives, sensitivity, model and engine
versions, settings and the cutoff time of its inputs.

Wet races, and laps without a dry race state, are declined rather than guessed.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models.pace_registry import load_pace_laps
from apex.models.stop_policy import StopPolicy
from apex.models.stop_registry import NAME as STOP_POLICY
from apex.models.stop_registry import load_stop_policy
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.simulation.engine import RaceSetup
from apex.simulation.runs import ENGINE_VERSION
from apex.simulation.snapshot import (
    RaceSnapshot,
    mid_race_setup,
    snapshot_from_features,
    with_stop_policy,
)
from apex.storage.schema import strategy_evaluation
from apex.strategy.optimiser import Decision, Optimiser, OptimiserConfig, Plan, race_context
from apex.strategy.runs import WindowContext, total_laps, window_context

Log = Callable[[str], None]
OPTIMISER_VERSION = 2


@dataclass
class DecisionContext:
    """The registered models one race's decisions use."""

    window: WindowContext
    policy: StopPolicy
    versions: dict[str, str]


def decision_context(
    engine: Engine, data_dir: Path, season: int, log: Log = print
) -> DecisionContext:
    """Registered models, plus pace, calibration and stop spread from earlier seasons.

    Raises:
        LookupError: when no stop policy is registered.
    """
    policy, version = load_stop_policy(engine, data_dir)
    window = window_context(engine, data_dir, season, log)
    # The rival-response model and the window calibration are not used here.
    skip = {"response", "window_calibration"}
    versions = {k: v for k, v in window.versions.items() if k not in skip}
    return DecisionContext(window, policy, {**versions, STOP_POLICY: f"v{version}"})


@dataclass
class LapDecision:
    """The decision at the end of one lap, or why there is none."""

    lap: int
    decision: Decision | None = None
    snapshot: RaceSnapshot | None = None
    skipped: str | None = None
    notes: tuple[str, ...] = field(default=())


def policy_setup(
    ctx: DecisionContext, snapshot: RaceSnapshot, pace_laps: pl.DataFrame, focus: str | None
) -> RaceSetup:
    """The race now, every car but ``focus`` following the stop policy."""
    window = ctx.window
    bundle = window.bundle
    setup = mid_race_setup(
        snapshot,
        window.pace,
        window.pace.current(pace_laps.filter(pl.col("lap") <= snapshot.lap)),
        {},
        bundle.calibration,
        bundle.pit,
        bundle.hazard,
        bundle.overtake.pass_curve(snapshot.circuit_id),
        bundle.start,
        stop_spread=window.stop_spread,
    )
    return with_stop_policy(setup, ctx.policy.curve(snapshot.total_laps), focus)


def decide_at(
    ctx: DecisionContext,
    snapshot: RaceSnapshot,
    pace_laps: pl.DataFrame,
    driver_id: str,
    config: OptimiserConfig,
    sensitivity: bool = True,
    previous: Plan | None = None,
    check: Callable[[], None] = lambda: None,
) -> Decision:
    """The decision for one car from a race state (shared with replay and live mode).

    ``previous`` is the plan advised before, if the car has not stopped since.
    """
    car = snapshot.car(driver_id)
    setup = policy_setup(ctx, snapshot, pace_laps, driver_id)
    optimiser = Optimiser(setup, driver_id, config, check)
    decision = optimiser.decide(
        car.compound_rule_met, race_context(snapshot, driver_id), sensitivity, previous
    )
    return replace(decision, notes=snapshot.notes)


def race_decisions(
    ctx: DecisionContext,
    data_dir: Path,
    event_id: str,
    driver_id: str,
    laps: Sequence[int],
    config: OptimiserConfig,
    log: Log = print,
) -> list[LapDecision]:
    """The decision at the end of each lap."""
    season, session = int(event_id[:4]), f"{event_id}-R"
    rows = (
        scan_lap_features(data_dir / "processed", (season,))
        .filter(pl.col("session_id") == session)
        .collect()
    )
    if rows.is_empty():
        raise LookupError(f"no feature rows for {session}")
    total = total_laps(ctx.window, event_id, str(rows["circuit_id"][0]))
    pace_laps, _ = load_pace_laps(data_dir / "processed", (season,))
    pace_laps = pace_laps.filter(pl.col("session_id") == session)
    out = []
    for lap in laps:
        if lap >= total - 1:
            out.append(LapDecision(lap, skipped="no lap left to stop on"))
            continue
        now = rows.filter(pl.col("lap") == lap + 1)
        if now["compound"].is_in(["intermediate", "wet"]).any():
            out.append(LapDecision(lap, skipped="cars on wet-weather tyres: dry races only"))
            continue
        try:
            mine = rows.filter((pl.col("driver_id") == driver_id) & (pl.col("lap") == lap + 2))[
                "compound"
            ].to_list()
            # The team knows which tyres it has just fitted.
            fitted = {driver_id: mine[0]} if mine and mine[0] in DRY_COMPOUNDS else {}
            snapshot = snapshot_from_features(rows, lap, total, fitted)
            if snapshot.track_status == "red":
                out.append(LapDecision(lap, skipped="red flag: free tyre change not modelled"))
                continue
            decision = decide_at(ctx, snapshot, pace_laps, driver_id, config)
        except LookupError as error:
            out.append(LapDecision(lap, skipped=str(error)))
            continue
        out.append(LapDecision(lap, decision, snapshot, notes=decision.notes))
        log(f"lap {lap}: {decision.action}")
    return out


def store_decisions(
    engine: Engine,
    event_id: str,
    found: Sequence[LapDecision],
    ctx: DecisionContext,
    config: OptimiserConfig,
    code_version: str,
    clock: Clock,
) -> int:
    """Insert every decision; return how many were stored."""
    now = clock.now()
    rows: list[dict[str, Any]] = []
    for lap in found:
        decision, snapshot = lap.decision, lap.snapshot
        if decision is None or snapshot is None or snapshot.cutoff_utc is None:
            continue
        chosen = decision.chosen
        first = chosen.plan[0] if chosen.plan else None
        rows.append(
            {
                "strategy_evaluation_id": uuid.uuid4(),
                "event_id": event_id,
                "lap": decision.lap,
                "driver_id": decision.driver_id,
                "position": decision.position,
                "track_status": snapshot.track_status,
                "context": list(decision.context),
                "action": decision.action,
                "next_stop_lap": first[0] if first else None,
                "next_compound": first[1] if first else None,
                "expected_points": chosen.points,
                "expected_position": chosen.position,
                "p_gain": chosen.p_gain,
                "p_lose": chosen.p_lose,
                "worst_points": chosen.worst_points,
                "tied_options": len(decision.ties),
                "options": [asdict(o) for o in decision.options],
                "sensitivity": [asdict(c) for c in decision.sensitivity],
                "model_versions": ctx.versions,
                "engine_version": ENGINE_VERSION,
                "iterations": chosen.iterations,
                "seed": config.seed,
                "assumptions": {
                    "optimiser_version": OPTIMISER_VERSION,
                    "config": asdict(config),
                    "rivals": "stop policy (real later stops not used)",
                    "calibration_seasons": list(ctx.window.seasons),
                    "models_may_include_event": True,
                    "red_flags_modelled": False,
                    "dry_only": True,
                    "notes": list(decision.notes),
                },
                "cutoff_utc": snapshot.cutoff_utc,
                "code_version": code_version,
                "created_at": now,
            }
        )
    if rows:
        with engine.begin() as conn:
            conn.execute(insert(strategy_evaluation), rows)
    return len(rows)


__all__ = [
    "OPTIMISER_VERSION",
    "DecisionContext",
    "LapDecision",
    "decide_at",
    "decision_context",
    "policy_setup",
    "race_decisions",
    "store_decisions",
]
