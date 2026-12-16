"""Joint pit decisions of a team through a race, with the registered models (decision T5).

As :mod:`apex.strategy.decision_runs`, for both cars at once. The shortest time between
teammates' pit exits is fitted on the seasons before the race. Decisions are stored in
``strategy.team_evaluation``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert

from apex.core.clock import Clock
from apex.features.store import scan_lap_features
from apex.models.double_stop import fit_separation, load_double_stops
from apex.models.pace_registry import load_pace_laps
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.simulation.runs import ENGINE_VERSION
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features
from apex.storage.schema import team_evaluation
from apex.strategy.decision_runs import DecisionContext, policy_setup
from apex.strategy.optimiser import Plan
from apex.strategy.runs import total_laps
from apex.strategy.standings import Standings
from apex.strategy.team import TeamConfig, TeamDecision, TeamOptimiser, with_teams

TEAM_VERSION = 2


def separation_before(engine: Engine, data_dir: Path, ctx: DecisionContext) -> float:
    """The pit-exit separation fitted on the context's seasons."""
    return fit_separation(load_double_stops(engine, data_dir, ctx.window.seasons))


@dataclass
class LapTeamDecision:
    """The team decision at the end of one lap, or why there is none."""

    lap: int
    decision: TeamDecision | None = None
    snapshot: RaceSnapshot | None = None
    skipped: str | None = None


def teams_of(rows: pl.DataFrame) -> dict[str, str]:
    """Team of every driver in a race's feature rows."""
    return {str(d): str(t) for d, t in rows.select("driver_id", "team_id").unique().iter_rows()}


def decide_team_at(
    ctx: DecisionContext,
    snapshot: RaceSnapshot,
    pace_laps: pl.DataFrame,
    teams: dict[str, str],
    team_id: str,
    separation_s: float,
    config: TeamConfig,
    sensitivity: bool = True,
    previous: Mapping[str, Plan] | None = None,
    check: Callable[[], None] = lambda: None,
) -> TeamDecision:
    """The decision for one team from a race state (shared with replay and live mode).

    ``previous`` is the plan advised before for each car, if neither has stopped since.

    Raises:
        LookupError: unless exactly two of its cars are running.
    """
    cars = sorted(
        (c for c in snapshot.cars if teams.get(c.driver_id) == team_id),
        key=lambda c: c.position,
    )
    if len(cars) != 2:
        raise LookupError(f"{len(cars)} car(s) of {team_id} running: nothing to coordinate")
    setup = with_teams(policy_setup(ctx, snapshot, pace_laps, None), teams, separation_s)
    drivers = (cars[0].driver_id, cars[1].driver_id)
    team = TeamOptimiser(setup, drivers, config, check)
    met = (cars[0].compound_rule_met, cars[1].compound_rule_met)
    pair = None if previous is None else (previous[drivers[0]], previous[drivers[1]])
    return team.decide(met, sensitivity, pair)


def race_team_decisions(
    ctx: DecisionContext,
    data_dir: Path,
    event_id: str,
    team_id: str,
    laps: Sequence[int],
    separation_s: float,
    config: TeamConfig,
) -> list[LapTeamDecision]:
    """The team's decision at the end of each lap.

    Raises:
        LookupError: when the race has no features or the team did not take part.
    """
    season, session = int(event_id[:4]), f"{event_id}-R"
    rows = (
        scan_lap_features(data_dir / "processed", (season,))
        .filter(pl.col("session_id") == session)
        .collect()
    )
    if rows.is_empty():
        raise LookupError(f"no feature rows for {session}")
    teams = teams_of(rows)
    if team_id not in teams.values():
        raise LookupError(f"{team_id} is not in {session}; teams: {sorted(set(teams.values()))}")
    total = total_laps(ctx.window, event_id, str(rows["circuit_id"][0]))
    pace_laps, _ = load_pace_laps(data_dir / "processed", (season,))
    pace_laps = pace_laps.filter(pl.col("session_id") == session)
    mine = [d for d, t in teams.items() if t == team_id]
    out = []
    for lap in laps:
        if lap >= total - 1:
            out.append(LapTeamDecision(lap, skipped="no lap left to stop on"))
            continue
        now = rows.filter(pl.col("lap") == lap + 1)
        if now["compound"].is_in(["intermediate", "wet"]).any():
            out.append(LapTeamDecision(lap, skipped="cars on wet-weather tyres: dry races only"))
            continue
        # The team knows which tyres it has just fitted.
        new = rows.filter(pl.col("driver_id").is_in(mine) & (pl.col("lap") == lap + 2))
        fitted = {
            str(d): str(c)
            for d, c in new.select("driver_id", "compound").iter_rows()
            if c in DRY_COMPOUNDS
        }
        try:
            snapshot = snapshot_from_features(rows, lap, total, fitted)
            if snapshot.track_status == "red":
                out.append(LapTeamDecision(lap, skipped="red flag: free tyre change not modelled"))
                continue
            decision = decide_team_at(
                ctx, snapshot, pace_laps, teams, team_id, separation_s, config
            )
        except LookupError as error:
            out.append(LapTeamDecision(lap, skipped=str(error)))
            continue
        out.append(LapTeamDecision(lap, decision, snapshot))
    return out


def store_team_decisions(
    engine: Engine,
    event_id: str,
    team_id: str,
    found: Sequence[LapTeamDecision],
    versions: dict[str, str],
    seasons: Sequence[int],
    separation_s: float,
    standings: Standings,
    config: TeamConfig,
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
        one, two = chosen.cars
        settings = asdict(config)
        settings["weights"] = dict(config.weights)
        rows.append(
            {
                "team_evaluation_id": uuid.uuid4(),
                "event_id": event_id,
                "lap": decision.lap,
                "team_id": team_id,
                "driver_1_id": one.driver_id,
                "driver_2_id": two.driver_id,
                "track_status": snapshot.track_status,
                "coordinated": decision.coordinated,
                "kind": chosen.kind,
                "action_1": one.action,
                "action_2": two.action,
                "team_points": chosen.points,
                "gain": chosen.gain,
                "gain_se": chosen.gain_se,
                "change_1": one.change,
                "change_2": two.change,
                "driver_limit": config.driver_limit,
                "options": [asdict(o) for o in decision.options],
                "sensitivity": [{"name": n, "gain": g} for n, g in decision.sensitivity],
                "championship": standings.to_dict(decision.drivers, team_id),
                "model_versions": versions,
                "engine_version": ENGINE_VERSION,
                "iterations": config.stages[-1][1],
                "seed": config.optimiser.seed,
                "assumptions": {
                    "team_version": TEAM_VERSION,
                    "config": settings,
                    "double_stop_s": separation_s,
                    "rivals": "stop policy (real later stops not used)",
                    "calibration_seasons": list(seasons),
                    "models_may_include_event": True,
                    "position_swaps_modelled": False,
                    "red_flags_modelled": False,
                    "dry_only": True,
                    "notes": list(snapshot.notes),
                },
                "cutoff_utc": snapshot.cutoff_utc,
                "code_version": code_version,
                "created_at": now,
            }
        )
    if rows:
        with engine.begin() as conn:
            conn.execute(insert(team_evaluation), rows)
    return len(rows)


__all__ = [
    "TEAM_VERSION",
    "LapTeamDecision",
    "decide_team_at",
    "race_team_decisions",
    "separation_before",
    "store_team_decisions",
    "teams_of",
]
