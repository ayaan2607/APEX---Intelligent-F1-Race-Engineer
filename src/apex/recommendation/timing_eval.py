"""Deciding when our car crosses the line against waiting for the whole field (decision R2).

Milestones 14 to 16 describe a lap once every car has finished it. A pit wall cannot wait
for that, so recommendations use :func:`apex.simulation.snapshot.snapshot_on_time`. Both
pictures are given to the same optimiser with the same random numbers, and both choices are
played out in the replay world of :mod:`apex.strategy.decision_eval`.

Waiting also means learning of a safety car that comes out meanwhile. Advice is recalculated
then (:mod:`apex.recommendation.triggers`), so the advice *in force* is compared: the last one
given before the field has finished the lap and at least :data:`ACT_WITHIN` before our car's
next crossing, while it can still reach the pits. The advice given at the line alone is
scored as well, to show what recalculating is worth.

Outcomes are simulated: HYPOTHETICAL. Cars in the pit lane at the line are left out (there
is nothing to decide), as are the races and laps Milestone 14 leaves out.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.domain.events.types import EventType
from apex.features.feed import RaceFeed
from apex.features.laps import SessionContext, availability_order, pit_source_of
from apex.models.pace_data import prepare_pace_laps
from apex.recommendation.triggers import Watcher
from apex.simulation.engine import RaceSetup, Stint, simulate
from apex.simulation.snapshot import (
    RaceSnapshot,
    snapshot_from_features,
    snapshot_on_time,
    with_stop_policy,
)
from apex.storage.db import create_engine_from_settings
from apex.storage.repositories.event_log import load_session_events
from apex.strategy.decision_eval import (
    FOCUS_PLACES,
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
from apex.strategy.optimiser import Decision, Optimiser, points_of, race_context
from apex.strategy.team_runs import teams_of

Log = Callable[[str], None]
ACT_WITHIN = timedelta(seconds=20)
"""Advice closer than this to our car's next crossing counts as too late for that lap."""
MAX_LOSS = 0.05
"""Simulated points per decision that deciding on time may cost."""


def _decide(
    ctx: EvaluationContext,
    config: DecisionConfig,
    snapshot: RaceSnapshot,
    laps: pl.DataFrame,
    driver: str,
) -> Decision:
    planner = replace(ctx.planner, pace_laps=laps)
    setup = with_stop_policy(
        planner_setup(planner, snapshot, {}), ctx.policy.curve(snapshot.total_laps), driver
    )
    met = snapshot.car(driver).compound_rule_met
    context = race_context(snapshot, driver)
    return Optimiser(setup, driver, config.optimiser).decide(met, context, sensitivity=False)


def _play(
    world: RaceSetup, driver: str, plans: list[tuple[tuple[int, str], ...]], config: DecisionConfig
) -> np.ndarray:
    """Finishing positions ``[plan, iteration]`` in the replay world."""
    k = [c.driver_id for c in world.cars].index(driver)
    length = 1 + max(len(p) for p in plans)
    variants = []
    for plan in plans:
        stints = [world.cars[k].strategy[0], *(Stint(lap, c) for lap, c in plan)]
        while len(stints) < length:
            stints.append(Stint(WHOLE_RACE + len(stints), stints[-1].compound))
        variants.append({driver: tuple(stints)})
    cars = tuple(replace(c, reacts=True) if c.driver_id == driver else c for c in world.cars)
    setup = replace(world, cars=cars, sc_pit_window=config.optimiser.reaction_laps)
    out = simulate(setup, config.iterations, config.seed, variants=variants)
    return out.position[:, k].reshape(len(plans), config.iterations)


@dataclass
class _Moment:
    """One decision lap of one car: what was known at the line, and at the last recalculation."""

    driver_id: str
    lap: int
    time: datetime
    full: RaceSnapshot
    deadline: datetime
    at_line: tuple[RaceSnapshot, pl.DataFrame]
    latest: tuple[RaceSnapshot, pl.DataFrame]
    recalculated: int = 0


def _collect(
    ctx: EvaluationContext, engine: Engine, event_id: str, rows: pl.DataFrame
) -> list[_Moment]:
    """Play the race once and keep what was known at each moment of advice."""
    total = race_distance(ctx.planner, event_id)
    results = ctx.planner.inputs.results.filter(
        (pl.col("event_id") == event_id)
        & ~pl.col("dnf").fill_null(True)
        & pl.col("position").is_not_null()
    )
    drivers = sorted(results["driver_id"].to_list())
    kinds = dict(decision_laps(rows, total))
    session = f"{event_id}-R"
    with engine.connect() as connection:
        events = load_session_events(connection, session)
    teams = teams_of(rows)
    context = SessionContext(session, int(event_id[:4]), str(rows["circuit_id"][0]), "R", teams)
    feed = RaceFeed(context, teams, pit_source_of(events))
    crossings = {
        (e.driver_id, e.lap): e.available_at_utc
        for e in events
        if e.event_type is EventType.LAP_COMPLETED
    }
    watchers = {d: Watcher((d,)) for d in drivers}
    now_open: dict[str, _Moment] = {}
    out: list[_Moment] = []

    def known(driver: str, moment: datetime) -> tuple[RaceSnapshot, pl.DataFrame]:
        table = feed.table()
        snapshot = snapshot_on_time(
            table, driver, total, moment, feed.track_status(), feed.retired()
        )
        return snapshot, prepare_pace_laps(table.lazy()).laps

    for moment, group in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        for driver, watcher in watchers.items():
            if watcher.due is None or watcher.due >= moment:
                continue
            due = watcher.due
            watcher.take(completed=False)
            entry = now_open.get(driver)
            if entry is None or due > entry.deadline:
                continue
            try:
                found = known(driver, due)
            except LookupError:
                continue
            if found[0].track_status != "red" and not found[0].car(driver).in_pit:
                entry.latest, entry.recalculated = found, entry.recalculated + 1
        batch = list(group)
        feed.apply(batch, moment)
        for driver, watcher in watchers.items():
            if not watcher.observe(feed.state, feed.track_status(), batch, moment):
                continue
            watcher.take(completed=True)
            now_open.pop(driver, None)
            lap = watcher.lap
            if lap not in kinds:
                continue
            try:
                full = snapshot_from_features(rows, lap, total)
                car = full.car(driver)
                if car.position not in FOCUS_PLACES or car.in_pit:
                    continue
                found = known(driver, moment)
            except LookupError:
                continue
            assert full.cutoff_utc is not None
            following = crossings.get((driver, lap + 1), full.cutoff_utc)
            entry = _Moment(
                driver,
                lap,
                moment,
                full,
                min(full.cutoff_utc, following - ACT_WITHIN),
                found,
                found,
            )
            now_open[driver] = entry
            out.append(entry)
    return out


def score_race_timing(
    ctx: EvaluationContext, engine: Engine, config: DecisionConfig, event_id: str
) -> list[dict[str, Any]]:
    """The decisions of every focus car of one race."""
    planner, session = ctx.planner, f"{event_id}-R"
    total = race_distance(planner, event_id)
    rows = planner.features.filter(pl.col("session_id") == session)
    kinds = dict(decision_laps(rows, total))
    whole = planner.pace_laps.filter(pl.col("session_id") == session)
    hindsight = ctx.hindsight[int(event_id[:4])]
    out: list[dict[str, Any]] = []
    for m in _collect(ctx, engine, event_id, rows):
        driver, lap = m.driver_id, m.lap
        try:
            waited = _decide(ctx, config, m.full, whole, driver).chosen.plan
            line = _decide(ctx, config, *m.at_line, driver).chosen.plan
            prompt = (
                _decide(ctx, config, *m.latest, driver).chosen.plan if m.recalculated else line
            )
            world = replay_setup(hindsight, rows, event_id, lap, total)
            points = points_of(_play(world, driver, [prompt, line, waited], config)).mean(axis=1)
        except (LookupError, ValueError):
            continue
        assert m.full.cutoff_utc is not None
        first = [p[0] if p and p[0][0] == lap + 1 else None for p in (prompt, waited)]
        out.append(
            {
                "event_id": event_id,
                "lap": lap,
                "kind": kinds[lap],
                "driver_id": driver,
                "position": m.full.car(driver).position,
                "waited_s": (m.full.cutoff_utc - m.time).total_seconds(),
                "recalculated": m.recalculated,
                "same_plan": prompt == waited,
                "same_next_lap": first[0] == first[1],
                "on_time": str(prompt),
                "at_line": str(line),
                "full_field": str(waited),
                "points_on_time": float(points[0]),
                "points_at_line": float(points[1]),
                "points_full_field": float(points[2]),
            }
        )
    return out


_WORKER: dict[str, Any] = {}


def _start_worker(ctx: EvaluationContext, config: DecisionConfig) -> None:
    single = replace(config.optimiser, threads=1)
    _WORKER["ctx"], _WORKER["config"] = ctx, replace(config, optimiser=single)
    _WORKER["engine"] = create_engine_from_settings()


def _work(event_id: str) -> list[dict[str, Any]]:
    return score_race_timing(_WORKER["ctx"], _WORKER["engine"], _WORKER["config"], event_id)


def summarise_timing(scores: pl.DataFrame) -> dict[str, Any]:
    """Points of deciding on time minus waiting, and how often the choice differs."""
    points = (scores["points_on_time"] - scores["points_full_field"]).to_numpy()
    low, high = clustered_interval(points, scores["event_id"].to_numpy())
    return {
        "decisions": scores.height,
        "races": scores["event_id"].n_unique(),
        "points": round(float(points.mean()), 4),
        "points_at_line_only": round(
            float((scores["points_at_line"] - scores["points_full_field"]).to_numpy().mean()), 4
        ),
        "recalculated": int((scores["recalculated"] > 0).sum()),
        "target_met": float(points.mean()) >= -MAX_LOSS,
        "interval90": [round(low, 4), round(high, 4)],
        "same_plan": round(float(scores["same_plan"].to_numpy().mean()), 4),
        "same_next_lap": round(float(scores["same_next_lap"].to_numpy().mean()), 4),
        "waited_s_median": round(float(np.median(scores["waited_s"].to_numpy())), 1),
    }


def run_timing_evaluation(
    engine: Engine, data_dir: Path, config: DecisionConfig, log: Log = print
) -> tuple[dict[str, Any], pl.DataFrame]:
    """On-time against full-field decisions on the test seasons."""
    if set(config.train_seasons) & set(config.test_seasons):
        raise ValueError("training and test seasons overlap")
    ctx = prepare_evaluation(engine, data_dir, config, log)
    races = [e for e in dry_races(ctx, config) if e not in SPECIAL_RULES]
    log(f"scoring {len(races)} races with {config.workers} worker(s)")
    with ProcessPoolExecutor(config.workers, None, _start_worker, (ctx, config)) as pool:
        rows = [row for part in pool.map(_work, races) for row in part]
    scores = pl.DataFrame(rows, infer_schema_length=None)
    return {
        "label": "HYPOTHETICAL: outcomes are simulated in a replay world",
        "train_seasons": list(config.train_seasons),
        "test_seasons": list(config.test_seasons),
        **summarise_timing(scores),
    }, scores


__all__ = [
    "MAX_LOSS",
    "run_timing_evaluation",
    "score_race_timing",
    "summarise_timing",
]
