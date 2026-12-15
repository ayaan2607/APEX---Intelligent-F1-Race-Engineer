"""Evaluation of joint decisions against two separate ones on real races (decision T3).

The replay world of :mod:`apex.strategy.decision_eval`, with both teammates on planned
stops: the rivals' stops, the neutralisations and the retirements are the real ones and
the parameters (the shortest time between teammates' pit exits too) are fitted on the
test season with hindsight. Two pairs of plans are played out with the same draws:

* **joint:** the pair the team optimiser recommends;
* **separate:** each car's own M05 decision.

When the team optimiser finds no gain the two are the same and the difference is zero.
The outcomes are simulated: HYPOTHETICAL, never evidence of points really lost. Teams
with a car that retired are left out, as are the races and laps M05 leaves out.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.models.double_stop import evaluate_separation, fit_separation, load_double_stops
from apex.simulation.engine import RaceSetup, Stint, simulate
from apex.simulation.snapshot import snapshot_from_features, with_stop_policy
from apex.strategy.decision_eval import (
    SPECIAL_RULES,
    WHOLE_RACE,
    DecisionConfig,
    EvaluationContext,
    clustered_interval,
    decision_laps,
    dry_races,
    planner_setup,
    prepare_evaluation,
    race_distance,
    replay_setup,
)
from apex.strategy.optimiser import points_of
from apex.strategy.team import Pair, TeamConfig, TeamDecision, TeamOptimiser, with_teams
from apex.strategy.team_runs import teams_of

Log = Callable[[str], None]
MAX_SECONDS = 10.0


@dataclass(frozen=True)
class TeamEvalConfig:
    """Seasons and replay settings (:class:`DecisionConfig`) and the team settings."""

    base: DecisionConfig = field(default_factory=DecisionConfig)
    team: TeamConfig = field(default_factory=TeamConfig)


@dataclass
class TeamEvalContext:
    """Models, and the pit-exit separation of the planner and of each replay world."""

    models: EvaluationContext
    separation_s: float
    world_separation_s: dict[int, float]


def prepare_team_evaluation(
    engine: Engine, data_dir: Path, config: TeamEvalConfig, log: Log = print
) -> TeamEvalContext:
    """Fit everything; the planner sees the training seasons only."""
    models = prepare_evaluation(engine, data_dir, config.base, log)
    known = load_double_stops(engine, data_dir, config.base.train_seasons)
    worlds = {
        season: fit_separation(load_double_stops(engine, data_dir, (season,)))
        for season in config.base.test_seasons
    }
    return TeamEvalContext(models, fit_separation(known), worlds)


def _decide(
    ctx: TeamEvalContext,
    config: TeamEvalConfig,
    rows: pl.DataFrame,
    lap: int,
    total: int,
    drivers: tuple[str, str],
    fitted: dict[str, str],
    sensitivity: bool = False,
) -> TeamDecision:
    """What the planner recommends from the race as known at the end of ``lap``."""
    planner = ctx.models.planner
    snapshot = snapshot_from_features(rows, lap, total, fitted)
    setup = with_stop_policy(
        planner_setup(planner, snapshot, {}), ctx.models.policy.curve(total), None
    )
    team = TeamOptimiser(with_teams(setup, teams_of(rows), ctx.separation_s), drivers, config.team)
    one, two = (snapshot.car(d).compound_rule_met for d in drivers)
    return team.decide((one, two), sensitivity)


def _next(pair: Pair, lap: int) -> list[tuple[int, str] | None]:
    """What each car does on the next lap: its stop, or nothing."""
    return [p[0] if p and p[0][0] == lap + 1 else None for p in pair]


def replay_pairs(
    world: RaceSetup, drivers: tuple[str, str], pairs: list[Pair], config: TeamEvalConfig
) -> np.ndarray:
    """Finishing positions ``[pair, iteration, car]`` in the replay world."""
    names = [c.driver_id for c in world.cars]
    k = [names.index(d) for d in drivers]
    length = 1 + max(len(plan) for pair in pairs for plan in pair)

    def stints(car: int, plan: tuple[tuple[int, str], ...]) -> tuple[Stint, ...]:
        out = [world.cars[car].strategy[0], *(Stint(lap, c) for lap, c in plan)]
        while len(out) < length:
            out.append(Stint(WHOLE_RACE + len(out), out[-1].compound))
        return tuple(out)

    cars = tuple(replace(c, reacts=True) if c.driver_id in drivers else c for c in world.cars)
    setup = replace(world, cars=cars, sc_pit_window=config.team.optimiser.reaction_laps)
    variants = [
        {d: stints(i, p) for d, i, p in zip(drivers, k, pair, strict=True)} for pair in pairs
    ]
    base = config.base
    result = simulate(setup, base.iterations, base.seed, variants=variants)
    return result.position[:, k].reshape(len(pairs), base.iterations, 2)


def score_race_teams(
    ctx: TeamEvalContext, config: TeamEvalConfig, event_id: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """Every team decision of one race: ``(rows, skipped)``."""
    planner, season = ctx.models.planner, int(event_id[:4])
    total = race_distance(planner, event_id)
    rows = planner.features.filter(pl.col("session_id") == f"{event_id}-R")
    teams = teams_of(rows)
    results = planner.inputs.results.filter(
        (pl.col("event_id") == event_id)
        & ~pl.col("dnf").fill_null(True)
        & pl.col("position").is_not_null()
    )
    finished = set(results["driver_id"].to_list())
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    for lap, kind in decision_laps(rows, total):
        try:
            world = replay_setup(ctx.models.hindsight[season], rows, event_id, lap, total)
        except (LookupError, ValueError) as error:
            skipped.append(f"{event_id} lap {lap}: {error}")
            continue
        world = with_teams(world, teams, ctx.world_separation_s[season])
        running = [c for c in world.cars if c.driver_id in finished]
        for team_id in sorted({teams[c.driver_id] for c in running}):
            cars = sorted(
                (c for c in running if teams[c.driver_id] == team_id), key=lambda c: c.grid
            )
            if len(cars) != 2:
                continue
            drivers = (cars[0].driver_id, cars[1].driver_id)
            fitted = {c.driver_id: c.strategy[0].compound for c in cars}
            start = time.perf_counter()
            try:
                decision = _decide(ctx, config, rows, lap, total, drivers, fitted)
            except (LookupError, ValueError) as error:
                skipped.append(f"{event_id} lap {lap} {team_id}: {error}")
                continue
            seconds = time.perf_counter() - start
            plain = next(o for o in decision.options if o.separate)
            chosen = decision.chosen
            finish = replay_pairs(world, drivers, [chosen.pair, plain.pair], config)
            points = points_of(finish).mean(axis=1)
            places = finish.mean(axis=1)
            out.append(
                {
                    "event_id": event_id,
                    "lap": lap,
                    "kind": kind,
                    "team_id": team_id,
                    "driver_1": drivers[0],
                    "driver_2": drivers[1],
                    "position_1": decision.positions[0],
                    "position_2": decision.positions[1],
                    "coordinated": decision.coordinated,
                    "acts_now": _next(chosen.pair, lap) != _next(plain.pair, lap),
                    "pair_kind": chosen.kind,
                    "separate_kind": plain.kind,
                    "joint": str(chosen.pair),
                    "separate": str(plain.pair),
                    "predicted_gain": chosen.gain,
                    "predicted_gain_se": chosen.gain_se,
                    "worst_change": min(c.change for c in chosen.cars),
                    "points_joint": float(points[0].sum()),
                    "points_separate": float(points[1].sum()),
                    "places_joint": float(places[0].mean()),
                    "places_separate": float(places[1].mean()),
                    "change_1": float(points[0, 0] - points[1, 0]),
                    "change_2": float(points[0, 1] - points[1, 1]),
                    "seconds": seconds,
                }
            )
    return out, skipped


_WORKER: dict[str, Any] = {}


def _start_worker(ctx: TeamEvalContext, config: TeamEvalConfig) -> None:
    # One thread per process; the numbers do not depend on it.
    single = replace(config.team.optimiser, threads=1)
    team = replace(config.team, optimiser=single)
    _WORKER["ctx"], _WORKER["config"] = ctx, replace(config, team=team)


def _work(event_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    return score_race_teams(_WORKER["ctx"], _WORKER["config"], event_id)


def score_teams(
    ctx: TeamEvalContext, config: TeamEvalConfig, log: Log = print
) -> tuple[pl.DataFrame, list[str]]:
    """Team decisions of every dry race without special rules: ``(scores, skipped)``."""
    races = dry_races(ctx.models, config.base)
    skipped = [f"{e}: {SPECIAL_RULES[e]}" for e in races if e in SPECIAL_RULES]
    races = [e for e in races if e not in SPECIAL_RULES]
    log(f"scoring team decisions of {len(races)} races with {config.base.workers} worker(s)")
    if config.base.workers > 1:
        with ProcessPoolExecutor(config.base.workers, None, _start_worker, (ctx, config)) as pool:
            parts = list(pool.map(_work, races))
    else:
        parts = [score_race_teams(ctx, config, e) for e in races]
    rows = [r for part, _ in parts for r in part]
    skipped += [s for _, part in parts for s in part]
    return pl.DataFrame(rows, infer_schema_length=None), skipped


def summarise_teams(scores: pl.DataFrame) -> dict[str, Any]:
    """Team points of joint against separate decisions in the replay world."""

    def gain(part: pl.DataFrame) -> dict[str, Any]:
        points = (part["points_joint"] - part["points_separate"]).to_numpy()
        low, high = clustered_interval(points, part["event_id"].to_numpy())
        return {
            "n": part.height,
            "points": round(float(points.mean()), 4),
            "interval90": [round(low, 4), round(high, 4)],
            "places": round(
                float((part["places_separate"] - part["places_joint"]).to_numpy().mean()), 4
            ),
            "predicted": round(float(part["predicted_gain"].to_numpy().mean()), 4),
            "better": round(float(np.mean(points > 0)), 4),
            "worse": round(float(np.mean(points < 0)), 4),
        }

    moved = scores.filter(pl.col("coordinated"))
    together = scores.filter(pl.col("separate_kind") == "stop together")
    return {
        "decisions": scores.height,
        "races": scores["event_id"].n_unique(),
        "coordinated": moved.height,
        "changes_next_lap": int(scores["acts_now"].sum()),
        "all": gain(scores),
        **({"when_coordinated": gain(moved)} if moved.height else {}),
        **({"separate_stops_together": gain(together)} if together.height else {}),
        **{
            str(kind): gain(part)
            for (kind,), part in scores.sort("kind").group_by("kind", maintain_order=True)
        },
        "worst_forecast_change": round(float(scores["worst_change"].to_numpy().min()), 4),
    }


def team_seconds(ctx: TeamEvalContext, config: TeamEvalConfig) -> float | None:
    """Seconds of one full decision (with sensitivity), alone on the machine.

    The race with the most laps at 20 % distance: about the longest case.
    """
    planner = ctx.models.planner
    races = [e for e in dry_races(ctx.models, config.base) if e not in SPECIAL_RULES]
    for event_id in sorted(races, key=lambda e: -race_distance(planner, e)):
        total = race_distance(planner, event_id)
        rows = planner.features.filter(pl.col("session_id") == f"{event_id}-R")
        teams = teams_of(rows)
        try:
            snapshot = snapshot_from_features(rows, int(total * 0.2), total)
        except LookupError:
            continue
        middle = snapshot.cars[len(snapshot.cars) // 2].driver_id
        cars = [c.driver_id for c in snapshot.cars if teams[c.driver_id] == teams[middle]]
        if len(cars) != 2:
            continue
        start = time.perf_counter()
        _decide(ctx, config, rows, int(total * 0.2), total, (cars[0], cars[1]), {}, True)
        return time.perf_counter() - start
    return None


def check_team_targets(
    double_stop: dict[str, Any], summary: dict[str, Any], limit: float, seconds: float | None
) -> dict[str, dict[str, Any]]:
    """The targets declared before the 2025 run: met or not, with the numbers."""
    gain = summary["all"]
    out = {
        "double_stop_cost": {
            "met": double_stop["mae_s"] < double_stop["mae_no_extra_loss_s"],
            "value": double_stop["mae_s"],
            "reference": double_stop["mae_no_extra_loss_s"],
        },
        "joint_not_worse": {
            "met": gain["points"] >= 0,
            "value": gain["points"],
            "reference": gain["interval90"],
        },
        "driver_limit": {
            "met": summary["worst_forecast_change"] >= -limit,
            "value": summary["worst_forecast_change"],
            "reference": -limit,
        },
    }
    if seconds is not None:
        out["speed"] = {
            "met": seconds < MAX_SECONDS,
            "value": round(seconds, 2),
            "reference": MAX_SECONDS,
        }
    return out


def run_team_evaluation(
    engine: Engine, data_dir: Path, config: TeamEvalConfig, log: Log = print
) -> tuple[dict[str, Any], pl.DataFrame]:
    """The double-stop model and the team decisions of the test seasons."""
    base = config.base
    if set(base.train_seasons) & set(base.test_seasons):
        raise ValueError("training and test seasons overlap")
    ctx = prepare_team_evaluation(engine, data_dir, config, log)
    pairs = load_double_stops(engine, data_dir, (*base.train_seasons, *base.test_seasons))
    double_stop = evaluate_separation(pairs, base.train_seasons)
    seconds = team_seconds(ctx, config)
    scores, skipped = score_teams(ctx, config, log)
    summary = summarise_teams(scores)
    report = {
        "label": "HYPOTHETICAL: outcomes are simulated in a replay world",
        "train_seasons": list(base.train_seasons),
        "test_seasons": list(base.test_seasons),
        "iterations": base.iterations,
        "seed": base.seed,
        "driver_limit": config.team.driver_limit,
        "double_stop": double_stop,
        "world_separation_s": {str(k): v for k, v in ctx.world_separation_s.items()},
        "decisions": summary,
        "decision_seconds": seconds,
        "wet_races": sorted(ctx.models.wet),
        "skipped": skipped,
        "targets": check_team_targets(double_stop, summary, config.team.driver_limit, seconds),
    }
    return report, scores


__all__ = [
    "TeamEvalConfig",
    "TeamEvalContext",
    "check_team_targets",
    "prepare_team_evaluation",
    "replay_pairs",
    "run_team_evaluation",
    "score_race_teams",
    "score_teams",
    "summarise_teams",
    "team_seconds",
]
