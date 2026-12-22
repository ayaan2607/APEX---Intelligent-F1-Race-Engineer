"""Simulate a ghost: Baseline and Ghost on the same random draws, and Reality beside them.

Both timelines are simulated by :class:`apex.strategy.optimiser.Optimiser` from one world,
with one seed, so every safety car, pit-lane time and lap-time draw is shared. The car's
plans are padded to one length, which keeps the draws aligned. The effect of the decision
is therefore read draw by draw: Ghost minus Baseline in the same simulated race.

Everything simulated is HYPOTHETICAL; Reality comes from the stored laps and results.
"""

from __future__ import annotations

import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any

import numpy as np
import polars as pl

from apex.ghost.scenario import MAX_STOPS, Checked, Plan, Scenario, check_plan, plan_text
from apex.ghost.world import World
from apex.simulation.engine import SimulationResult
from apex.simulation.runs import ENGINE_VERSION
from apex.strategy.optimiser import Optimiser, OptimiserConfig, points_of

LABEL = "HYPOTHETICAL"
GHOST_VERSION = 1
Z90 = 1.645


def _quiet[F: Callable[..., Any]](function: F) -> F:
    """Unknown values (laps after retirements, cars retired in both) are expected here."""

    @wraps(function)
    def run(*args: Any, **kwargs: Any) -> Any:
        with warnings.catch_warnings(), np.errstate(invalid="ignore"):
            warnings.simplefilter("ignore", RuntimeWarning)
            return function(*args, **kwargs)

    return run  # type: ignore[return-value]


@dataclass(frozen=True)
class GhostRun:
    """The result of one calculation (JSON parts)."""

    scenario: Scenario
    checked: Checked
    result: dict[str, Any]


def _quantiles(values: np.ndarray, axis: int = 0) -> dict[str, list[float] | float]:
    with warnings.catch_warnings():
        # Laps after every simulated car has retired have no value: shown as unknown.
        warnings.simplefilter("ignore", RuntimeWarning)
        q10, q50, q90 = np.nanquantile(values, (0.1, 0.5, 0.9), axis=axis)
    return {"p10": _round(q10), "median": _round(q50), "p90": _round(q90)}


def _round(values: Any, digits: int = 3) -> Any:
    array = np.asarray(values, dtype=float)
    out = np.where(np.isfinite(array), np.round(array, digits), np.nan)
    if out.ndim == 0:
        return None if np.isnan(out) else float(out)
    return [None if np.isnan(v) else float(v) for v in out.tolist()]


def _positions(times: np.ndarray) -> np.ndarray:
    """Place of every car after every lap from race times ``[iteration, car, lap]``."""
    key = np.where(np.isfinite(times), times, np.inf)
    return np.argsort(np.argsort(key, axis=1, kind="stable"), axis=1, kind="stable") + 1


@_quiet
def timeline(result: SimulationResult, k: int, first: int, last: int) -> dict[str, Any]:
    """One car's simulated race from lap ``first`` to ``last`` (ends of laps)."""
    times = result.race_time_by_lap
    stops, age, fitted = result.stops_by_lap, result.tyre_age_by_lap, result.compound_by_lap
    if times is None or stops is None or age is None or fitted is None:
        raise ValueError("the simulation was run without a trace")
    laps = list(range(first, last + 1))
    window = times[:, :, first : last + 1]
    places = _positions(window)[:, k, :].astype(float)
    alive = np.isfinite(window[:, k, :])
    places[~alive] = np.nan
    leader = np.min(np.where(np.isfinite(window), window, np.inf), axis=1)
    gap = np.where(alive, window[:, k, :] - leader, np.nan)
    lap_time = np.diff(times[:, k, first - 1 : last + 1], axis=1) if first > 0 else None
    made = stops[:, k, first : last + 1].astype(float)
    stopped_now = np.diff(stops[:, k, first - 1 : last + 1], axis=1) > 0 if first > 0 else None
    names = np.array(result.compounds)
    on = fitted[:, k, first : last + 1]
    shares = {
        str(name): _round(np.mean(on == i, axis=0))
        for i, name in enumerate(names)
        if (on == i).any()
    }
    out: dict[str, Any] = {
        "laps": laps,
        "position": _quantiles(places),
        "gap_to_leader_s": _quantiles(gap),
        "stops_mean": _round(np.nanmean(np.where(alive, made, np.nan), axis=0), 3),
        "tyre_age": _quantiles(np.where(alive, age[:, k, first : last + 1], np.nan)),
        "compound_share": shares,
        "running": _round(alive.mean(axis=0)),
    }
    if lap_time is not None and stopped_now is not None:
        finite = np.isfinite(lap_time) & alive
        out["lap_time_s"] = _quantiles(np.where(finite, lap_time, np.nan))
        out["stop_share"] = _round(np.mean(stopped_now & alive, axis=0))
    return out


@_quiet
def finish(result: SimulationResult, k: int, position_now: int) -> dict[str, Any]:
    """The finishing distribution of car ``k``."""
    pos = result.position[:, k]
    finished = np.isfinite(result.finish_time_s[:, k])
    counts = np.bincount(pos, minlength=len(result.drivers) + 1)[1:]
    return {
        "position_mean": _round(pos.mean()),
        "position": _quantiles(pos.astype(float)),
        "distribution": _round(counts / pos.size, 4),
        "points_mean": _round(points_of(pos).mean()),
        "p_gain": _round(np.mean(pos < position_now)),
        "p_hold": _round(np.mean(pos == position_now)),
        "p_lose": _round(np.mean(pos > position_now)),
        "p_finish": _round(finished.mean()),
        "worst_10pct_points": _round(np.sort(points_of(pos))[: max(1, pos.size // 10)].mean()),
    }


@_quiet
def effect(base: SimulationResult, ghost: SimulationResult, k: int, first: int) -> dict[str, Any]:
    """Ghost against Baseline, draw by draw: places, points and time gained (positive = better)."""
    places = base.position[:, k] - ghost.position[:, k]
    points = points_of(ghost.position[:, k]) - points_of(base.position[:, k])
    n = places.size

    def mean_ci(values: np.ndarray) -> dict[str, float | None]:
        se = values.std(ddof=1) / np.sqrt(values.size) if values.size > 1 else 0.0
        mean = values.mean() if values.size else np.nan
        return {
            "mean": _round(mean),
            "low": _round(mean - Z90 * se),
            "high": _round(mean + Z90 * se),
        }

    both = np.isfinite(ghost.finish_time_s[:, k]) & np.isfinite(base.finish_time_s[:, k])
    gained = base.finish_time_s[both, k] - ghost.finish_time_s[both, k]
    out: dict[str, Any] = {
        "iterations": n,
        "places_gained": mean_ci(places.astype(float)),
        "points_gained": mean_ci(points),
        "p_ghost_ahead": _round(np.mean(places > 0)),
        "p_same": _round(np.mean(places == 0)),
        "p_ghost_behind": _round(np.mean(places < 0)),
        "time_gained_s": {**mean_ci(gained), **_quantiles(gained)} if gained.size else None,
    }
    tb, tg = base.race_time_by_lap, ghost.race_time_by_lap
    if tb is not None and tg is not None:
        lead_b = np.min(np.where(np.isfinite(tb), tb, np.inf), axis=1)
        lead_g = np.min(np.where(np.isfinite(tg), tg, np.inf), axis=1)
        gap_b, gap_g = tb[:, k, first:] - lead_b[:, first:], tg[:, k, first:] - lead_g[:, first:]
        ok = np.isfinite(gap_b) & np.isfinite(gap_g)
        diff = np.where(ok, gap_b - gap_g, np.nan)
        pos_b = _positions(tb[:, :, first:])[:, k, :].astype(float)
        pos_g = _positions(tg[:, :, first:])[:, k, :].astype(float)
        out["by_lap"] = {
            "time_gained_s": _round(np.nanmean(diff, axis=0)),
            "places_gained": _round(np.mean(np.where(ok, pos_b - pos_g, 0.0), axis=0)),
        }
    return out


def reality(world: World) -> dict[str, Any]:
    """What happened to the car from the branch lap on (stored laps and result)."""
    race, driver = world.race, world.driver_id
    rows = race.rows.filter(
        (pl.col("driver_id") == driver) & (pl.col("lap") > world.snapshot.lap)
    ).sort("lap")
    laps, places, gaps, compounds, ages, stops = [], [], [], [], [], []
    for row in rows.iter_rows(named=True):
        done = int(row["lap"]) - 1  # the row describes the start of the next lap
        laps.append(done)
        places.append(row["order_at_line"])
        gap = row["gap_to_leader_at_line_ms"]
        gaps.append(None if gap is None else round(gap / 1000.0, 3))
        compounds.append(row["compound"])
        ages.append(row["tyre_age_laps"])
        stops.append(row["pit_stops"])
    results = race.context.window.inputs.results.filter(
        (pl.col("event_id") == race.event_id) & (pl.col("driver_id") == driver)
    )
    result = results.row(0, named=True) if results.height else {}
    return {
        "label": "HISTORICAL",
        "laps": laps,
        "position": places,
        "gap_to_leader_s": gaps,
        "compound": compounds,
        "tyre_age": ages,
        "stops": stops,
        "plan": plan_text(world.baseline),
        "finish_position": result.get("position"),
        "retired": bool(result.get("dnf")) if result else None,
        "laps_completed": result.get("laps"),
    }


def calibration(base_line: dict[str, Any], real: dict[str, Any]) -> dict[str, Any]:
    """How closely Baseline follows Reality: the simulator's own error in this race."""
    sim = dict(zip(base_line["laps"], base_line["position"]["median"], strict=True))
    low = dict(zip(base_line["laps"], base_line["position"]["p10"], strict=True))
    high = dict(zip(base_line["laps"], base_line["position"]["p90"], strict=True))
    pairs = [
        (lap, p, sim[lap], low[lap], high[lap])
        for lap, p in zip(real["laps"], real["position"], strict=True)
        if p is not None and sim.get(lap) is not None
    ]
    if not pairs:
        return {"laps_compared": 0}
    errors = [abs(p - s) for _, p, s, _, _ in pairs]
    inside = [lo <= p <= hi for _, p, _, lo, hi in pairs]
    return {
        "laps_compared": len(pairs),
        "position_error_mean": _round(np.mean(errors)),
        "inside_10_90": _round(np.mean(inside)),
    }


def simulate_ghost(world: World, scenario: Scenario) -> GhostRun:
    """Baseline and the scenario's plan in ``world``, with everything to show and store.

    Raises:
        ValueError: when the plan cannot be driven (:func:`check_plan`).
    """
    checked = check_plan(scenario.plan, world.snapshot, world.driver_id)
    if len(world.baseline) > MAX_STOPS:
        raise ValueError(
            f"{world.driver_id} really stopped {len(world.baseline)} more times after lap"
            f" {world.snapshot.lap}: more than the {MAX_STOPS} the simulator follows, so there is"
            " no baseline to compare with"
        )
    config = OptimiserConfig(seed=scenario.seed, reaction_laps=world.reaction_laps)
    optimiser = Optimiser(world.setup, world.driver_id, config)
    k, lap = optimiser.k, world.snapshot.lap
    plans: Sequence[Plan] = (world.baseline, checked.plan)
    base, ghost = (optimiser.run(p, scenario.iterations, trace=True) for p in plans)
    last = world.setup.laps
    now = world.snapshot.car(world.driver_id).position
    real = reality(world)
    lines: dict[str, dict[str, Any]] = {
        "baseline": {
            "plan": plan_text(world.baseline),
            "timeline": timeline(base, k, lap, last),
            "finish": finish(base, k, now),
        },
        "ghost": {
            "plan": plan_text(checked.plan),
            "timeline": timeline(ghost, k, lap, last),
            "finish": finish(ghost, k, now),
        },
    }
    result = {
        "label": LABEL,
        "ghost_version": GHOST_VERSION,
        "engine_version": ENGINE_VERSION,
        "model_versions": world.race.context.versions,
        "world": world.kind,
        "branch": {
            "event_id": world.race.event_id,
            "lap": lap,
            "total_laps": world.race.total_laps,
            "driver_id": world.driver_id,
            "position": now,
            "compound": world.snapshot.car(world.driver_id).compound,
            "tyre_age": world.snapshot.car(world.driver_id).tyre_age,
            "stops": world.snapshot.car(world.driver_id).stops,
            "track_status": world.snapshot.track_status,
            "cutoff_utc": None
            if world.snapshot.cutoff_utc is None
            else world.snapshot.cutoff_utc.isoformat(),
        },
        "iterations": scenario.iterations,
        "seed": scenario.seed,
        "same_plan": tuple(world.baseline) == checked.plan,
        "reality": real,
        "timelines": lines,
        "effect": effect(base, ghost, k, lap),
        "baseline_against_reality": calibration(lines["baseline"]["timeline"], real),
        "warnings": list(checked.warnings),
        "notes": list(world.notes),
        "assumptions": [*world.assumptions, *checked.assumptions],
    }
    return GhostRun(replace(scenario, plan=checked.plan), checked, result)


__all__ = [
    "GHOST_VERSION",
    "LABEL",
    "GhostRun",
    "calibration",
    "effect",
    "finish",
    "reality",
    "simulate_ghost",
    "timeline",
]
