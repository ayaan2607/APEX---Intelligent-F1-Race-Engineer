"""Judging stint limits against each other (``docs/models/stint-limits.md``).

Every candidate decides the same moments of the same races with the same models. The plans
are then driven in one replay world whose tyre curve is first corrected with the judged
season's own lap times on old tyres (:func:`old_tyre_loss`), so that long stints do not win
only because the curve flatters them.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from typing import Any

import numpy as np
import polars as pl

from apex.models.race_pace import RacePace
from apex.simulation.engine import RaceSetup, Stint, simulate
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features, with_stop_policy
from apex.strategy.decision_eval import (
    FOCUS_PLACES,
    SPECIAL_RULES,
    WHOLE_RACE,
    DecisionConfig,
    EvaluationContext,
    decision_laps,
    dry_races,
    planner_setup,
    race_distance,
    replay_setup,
    usual_plans,
)
from apex.strategy.optimiser import (
    COMPOUNDS,
    PRESENT_LIMITS,
    Limits,
    Optimiser,
    Plan,
    points_of,
    race_context,
)
from apex.strategy.stint_limits import learned_limits

PRESENT = "present"
QUANTILES = {"learned_90": 0.90, "learned_95": 0.95, "learned_99": 0.99}
CANDIDATES = (PRESENT, "soft_30", *QUANTILES)
AGE_GROUPS = (16, 21, 26, 31)
"""First tyre age of each group of old tyres; the last group has no end."""
OWN_AGES = (6, 15)
MIN_OWN_LAPS = 4
MIN_GROUP = 20
MIN_GAIN = 0.05
MAX_LOSS = 0.05
NEUTRAL_GAIN = 0.3
MAX_SLOWDOWN = 1.2
Loss = dict[str, tuple[float, ...]]
LimitsOf = Mapping[str, Mapping[str, Limits]]
"""Limits per race and candidate."""


def candidate_limits(
    stints: pl.DataFrame, event_id: str, forward: bool = True
) -> dict[str, Limits]:
    """Every candidate's limits for one race.

    ``forward=False`` learns from all of ``stints`` (2023, which has no earlier season).
    """
    before = event_id if forward else None
    out: dict[str, Limits] = {PRESENT: PRESENT_LIMITS, "soft_30": (30, *PRESENT_LIMITS[1:])}
    for name, quantile in QUANTILES.items():
        out[name] = learned_limits(stints, quantile, before)
    return out


def old_tyre_loss(laps: pl.DataFrame, pace: RacePace) -> Loss:
    """Seconds per lap the curve misses on old tyres, per compound and age group.

    Args:
        laps: Clean race laps of the judged season (``pace_laps`` of its context).
        pace: The judging world's tyre curve.
    """
    parts = []
    for (_, circuit), race in laps.filter(pl.col("age") > 0).group_by("session_id", "circuit_id"):
        temperature = race["track_temp_c"].drop_nulls().median()
        table = pace.tyre_table(str(circuit), 35.0 if temperature is None else float(temperature))  # type: ignore[arg-type]
        for compound in COMPOUNDS:
            own = race.filter(pl.col("compound") == compound)
            curve = np.asarray(table[compound])
            ages = own["age"].to_numpy().astype(int)
            parts.append(
                own.with_columns(
                    missed=pl.col("y") - pl.Series(curve[np.minimum(ages, curve.size - 1)]),
                    full=pl.Series(ages, dtype=pl.Int64),
                )
            )
    return loss_of_stints(pl.concat(parts))


def loss_of_stints(laps: pl.DataFrame) -> Loss:
    """:func:`old_tyre_loss` from laps with ``missed`` (time minus curve) and ``full`` (age)."""
    stint = ["session_id", "driver_id", "stint", "compound"]
    found = laps.with_columns(
        left=pl.col("missed") - pl.col("missed").median().over("session_id", "lap")
    )
    own = (
        found.filter(pl.col("full").is_between(*OWN_AGES))
        .group_by(stint)
        .agg(level=pl.col("left").median(), own=pl.len())
        .filter(pl.col("own") >= MIN_OWN_LAPS)
    )
    old = found.join(own, on=stint).filter(pl.col("full") >= AGE_GROUPS[0])
    old = old.with_columns(
        group=pl.sum_horizontal(*((pl.col("full") >= a).cast(pl.Int64) for a in AGE_GROUPS)) - 1
    )
    medians = old.group_by([*stint, "group"]).agg(
        extra=(pl.col("left") - pl.col("level")).median()
    )
    out: Loss = {}
    for compound in COMPOUNDS:
        values: list[float] = []
        for group in range(len(AGE_GROUPS)):
            part = medians.filter((pl.col("compound") == compound) & (pl.col("group") == group))
            if part.height >= MIN_GROUP:
                values.append(max(0.0, float(part["extra"].median())))  # type: ignore[arg-type]
            else:
                values.append(values[-1] if values else 0.0)
        out[compound] = tuple(values)
    return out


def corrected(world: RaceSetup, loss: Loss) -> RaceSetup:
    """The replay world with ``loss`` added to its tyre curve."""
    if world.tyre_table is None:
        raise ValueError("the replay world needs a tyre table")
    table = {}
    for compound, values in world.tyre_table.items():
        group = np.searchsorted(AGE_GROUPS, np.arange(len(values)), side="right") - 1
        extra = np.where(group >= 0, np.asarray(loss[compound])[np.maximum(group, 0)], 0.0)
        table[compound] = tuple(float(v) for v in np.asarray(values) + extra)
    return replace(world, tyre_table=table)


def _points(
    world: RaceSetup, k: int, plans: Sequence[tuple[Plan, bool]], config: DecisionConfig
) -> list[float]:
    """Mean points of car ``k`` for each ``(plan, reacts)`` in the replay world."""
    current = world.cars[k].strategy[0]
    length = 2 + max(len(p) for p, _ in plans)
    out = []
    for plan, reacts in plans:
        stints = [current, *(Stint(lap, c) for lap, c in plan)]
        stints += [Stint(WHOLE_RACE + i, stints[-1].compound) for i in range(length - len(stints))]
        cars = list(world.cars)
        cars[k] = replace(cars[k], strategy=tuple(stints), reacts=reacts)
        setup = replace(world, cars=tuple(cars), sc_pit_window=config.optimiser.reaction_laps)
        result = simulate(setup, config.iterations, config.seed)
        out.append(float(points_of(result.position[:, k]).mean()))
    return out


def _rest(stints: Sequence[Stint]) -> Plan:
    return tuple((s.lap, s.compound) for s in stints[1:])


def _decide(
    ctx: EvaluationContext,
    config: DecisionConfig,
    snapshot: RaceSnapshot,
    driver: str,
    limits: Mapping[str, Limits],
) -> dict[str, Plan]:
    """Every candidate's plan; equal limits share one calculation."""
    setup = with_stop_policy(
        planner_setup(ctx.planner, snapshot, usual_plans(ctx.planner, snapshot)),
        ctx.policy.curve(snapshot.total_laps),
        driver,
    )
    met, context = snapshot.car(driver).compound_rule_met, race_context(snapshot, driver)
    known: dict[Limits, Plan] = {}
    for value in limits.values():
        if value not in known:
            options = replace(config.optimiser, stint_limits=value)
            decision = Optimiser(setup, driver, options).decide(met, context, sensitivity=False)
            known[value] = decision.chosen.plan
    return {name: known[value] for name, value in limits.items()}


def score_race(
    ctx: EvaluationContext,
    config: DecisionConfig,
    loss: Loss,
    limits: Mapping[str, Limits],
    event_id: str,
) -> list[dict[str, Any]]:
    """Points of every candidate at every decision of one race, in both worlds."""
    planner = ctx.planner
    total = race_distance(planner, event_id)
    rows = planner.features.filter(pl.col("session_id") == f"{event_id}-R")
    results = planner.inputs.results.filter(
        (pl.col("event_id") == event_id)
        & ~pl.col("dnf").fill_null(True)
        & pl.col("position").is_not_null()
    )
    finished = set(results["driver_id"].to_list())
    out = []
    for lap, kind in decision_laps(rows, total):
        try:
            world = replay_setup(ctx.hindsight[int(event_id[:4])], rows, event_id, lap, total)
            places = snapshot_from_features(rows, lap, total)
        except (LookupError, ValueError):
            continue
        for car in places.cars:
            if car.position not in FOCUS_PLACES or car.driver_id not in finished:
                continue
            driver = car.driver_id
            try:
                k = [c.driver_id for c in world.cars].index(driver)
                fitted = world.cars[k].strategy[0].compound
                snapshot = snapshot_from_features(rows, lap, total, {driver: fitted})
                plans = _decide(ctx, config, snapshot, driver, limits)
                usual = usual_plans(planner, snapshot, config.optimiser.reaction_laps)[driver]
            except (LookupError, ValueError):
                continue
            driven = {**plans, "usual": _rest(usual)}
            jobs = [(p, True) for p in driven.values()]
            jobs.append((_rest(world.cars[k].strategy), False))
            names = [*driven, "actual"]
            row: dict[str, Any] = {
                "event_id": event_id,
                "lap": lap,
                "kind": kind,
                "driver_id": driver,
                **{f"plan_{n}": str(p) for n, p in plans.items()},
            }
            for label, setup in (("", corrected(world, loss)), ("raw_", world)):
                values = _points(setup, k, jobs, config)
                row |= {f"{label}{n}": v for n, v in zip(names, values, strict=True)}
            out.append(row)
    return out


_WORKER: dict[str, Any] = {}


def _start(ctx: EvaluationContext, config: DecisionConfig, loss: Loss, limits: LimitsOf) -> None:
    _WORKER["job"] = (ctx, config, loss, limits)


def _work(event_id: str) -> list[dict[str, Any]]:
    ctx, config, loss, limits = _WORKER["job"]
    return score_race(ctx, config, loss, limits[event_id], event_id)


def score_limits(
    ctx: EvaluationContext,
    config: DecisionConfig,
    limits_for: Callable[[str], Mapping[str, Limits]],
    log: Callable[[str], None] = print,
) -> tuple[pl.DataFrame, Loss, dict[str, dict[str, Limits]]]:
    """Score every candidate on the dry races of one season without special rules."""
    (season,) = config.test_seasons
    hindsight = ctx.hindsight[season]
    laps = hindsight.pace_laps
    if config.replay_until is not None:
        laps = laps.filter(pl.col("session_id").str.slice(0, 7) < config.replay_until)
    loss = old_tyre_loss(laps, hindsight.pace)
    races = [e for e in dry_races(ctx, config) if e not in SPECIAL_RULES]
    limits = {e: dict(limits_for(e)) for e in races}
    log(f"{season}: {len(races)} races, {config.workers} worker(s)")
    with ProcessPoolExecutor(config.workers, None, _start, (ctx, config, loss, limits)) as pool:
        rows = [row for part in pool.map(_work, races) for row in part]
    return pl.DataFrame(rows, infer_schema_length=None), loss, limits


def slowdown(
    ctx: EvaluationContext, config: DecisionConfig, limits: LimitsOf, name: str, count: int = 12
) -> float:
    """Time of full decisions with the limits of ``name`` over the present ones.

    Sum over one mid-race decision in each of the first ``count`` races, run one at a time.
    """
    spent = {PRESENT: 0.0, name: 0.0}
    for event_id in sorted(limits)[:count]:
        total = race_distance(ctx.planner, event_id)
        rows = ctx.planner.features.filter(pl.col("session_id") == f"{event_id}-R")
        snapshot = snapshot_from_features(rows, int(0.4 * total), total)
        car = snapshot.cars[len(snapshot.cars) // 2]
        setup = with_stop_policy(
            planner_setup(ctx.planner, snapshot, {}), ctx.policy.curve(total), car.driver_id
        )
        for which in spent:
            options = replace(config.optimiser, stint_limits=limits[event_id][which])
            start = time.perf_counter()
            Optimiser(setup, car.driver_id, options).decide(car.compound_rule_met)
            spent[which] += time.perf_counter() - start
    return spent[name] / spent[PRESENT]


def gains(scores: pl.DataFrame, name: str, against: str = PRESENT, world: str = "") -> float:
    """Mean points per decision of ``name`` minus ``against``."""
    return float((scores[world + name] - scores[world + against]).mean())  # type: ignore[arg-type]


def choose_limits(scores: Mapping[int, pl.DataFrame]) -> str | None:
    """The candidate the frozen rule picks, or ``None`` when none is eligible."""
    both = pl.concat(list(scores.values()), how="diagonal_relaxed")
    eligible = {
        name: gains(both, name)
        for name in CANDIDATES
        if name != PRESENT
        and gains(both, name) >= MIN_GAIN
        and all(gains(s, name) >= -MAX_LOSS for s in scores.values())
    }
    return max(eligible, key=lambda n: eligible[n]) if eligible else None


def targets(scores: Mapping[int, pl.DataFrame], name: str, slowdown: float) -> dict[str, bool]:
    """The four targets of the final score (2025 and 2026)."""
    neutral = scores[2026].filter(pl.col("kind") == "neutral")
    return {
        "all_advice": all(gains(s, name) >= -MAX_LOSS for s in scores.values()),
        "neutral_2026": gains(neutral, name) >= NEUTRAL_GAIN,
        "against_teams": all(gains(s, name) >= 0 for s in scores.values()),
        "speed": slowdown <= MAX_SLOWDOWN,
    }


__all__ = [
    "CANDIDATES",
    "PRESENT",
    "candidate_limits",
    "choose_limits",
    "corrected",
    "gains",
    "loss_of_stints",
    "old_tyre_loss",
    "score_limits",
    "score_race",
    "slowdown",
    "targets",
]
