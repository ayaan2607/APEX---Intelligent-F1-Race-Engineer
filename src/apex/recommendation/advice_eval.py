"""Is steadier advice as good, what does delay cost, are undercut alerts right? (decision V6).

Every stored dry race is played once. At each moment at which advice would be recalculated
(:mod:`apex.recommendation.triggers`) the plans of a few cars are compared, and each *variant*
chooses from the same simulations: ``fresh`` always takes the best plan, the others
(:class:`Variant`) hold on to what they called for the next lap unless that is clearly beaten.

* **Flips**: advice for the next lap that contradicts what the advice before it had planned
  for that lap, without a stop in between.
* **Cost**: for every lap, the plan in force when our car could last be called in is played out
  in the replay world of :mod:`apex.strategy.decision_eval`. Equal plans cost nothing.
* **Delay**: the same with every advice arriving :data:`DELAY` later. If nothing new arrived in
  time, the advice of the lap before still stands.
* **Undercut alerts**: at each crossing of the line, for every car close behind, the numbers an
  alert is based on and whether that car really stopped within the next laps.

Models are fitted on the training seasons. The undercut calibration always comes from
:data:`CALIBRATION_SEASONS`, so it has seen those seasons when they are the ones tested.
Costs are simulated: HYPOTHETICAL.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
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
from apex.models.stop_forecast import (
    HORIZONS,
    CarSituation,
    NeutralRates,
    StopForecaster,
    offset_so_far,
)
from apex.models.stop_policy import COVER_GAP_S
from apex.models.stop_registry import load_stop_rows
from apex.models.window_calibration import WindowCalibration
from apex.recommendation.alerts import REST_LAPS, AlertConfig
from apex.recommendation.timing_eval import MAX_LOSS, _play
from apex.recommendation.triggers import ACT_WITHIN, Watcher, condition
from apex.simulation.snapshot import (
    RaceSnapshot,
    mid_race_setup,
    snapshot_from_features,
    snapshot_on_time,
    with_stop_policy,
)
from apex.storage.db import create_engine_from_settings
from apex.storage.repositories.event_log import load_session_events
from apex.strategy.backtest import cross_season_scores
from apex.strategy.decision_eval import (
    SPECIAL_RULES,
    DecisionConfig,
    EvaluationContext,
    clustered_interval,
    dry_races,
    planner_setup,
    prepare_evaluation,
    race_distance,
    replay_setup,
    usual_plans,
)
from apex.strategy.optimiser import Optimiser, Plan, carried, points_of, stops_next
from apex.strategy.pit_window import PitWindowEvaluator, WindowConfig
from apex.strategy.team_runs import teams_of

Log = Callable[[str], None]
FRESH = "fresh"
ADVICE_PLACES = (1, 4, 8, 12)
ALERT_PLACES = (1, 3, 6, 9, 12, 15)
CHOSEN_AT = 0.2
"""The cars at these places after this share of the race are followed to its end."""
DELAY = timedelta(seconds=8)
"""About 3 s until OpenF1 publishes a lap plus the 5 s allowed for the calculation."""
CALIBRATION_SEASONS = (2023, 2024)
LAST_LAPS = 5
MIN_FEWER_FLIPS = 1 / 3
MIN_LIFT = 1.5


@dataclass(frozen=True)
class Variant:
    """One way to hold on to the call made before.

    Attributes:
        margin: Points another call must gain.
        z: And this many standard errors.
        through: Also when the track status has changed since.
    """

    margin: float
    z: float
    through: bool

    @property
    def name(self) -> str:
        """Short name for reports."""
        return f"{self.margin:g} points, {self.z:g} se{', through' if self.through else ''}"


VARIANTS = (
    Variant(0.0, 1.0, False),
    Variant(0.05, 2.0, False),
    Variant(0.0, 1.0, True),
    Variant(0.05, 2.0, True),
    Variant(0.1, 2.0, True),
    Variant(0.2, 2.0, True),
    Variant(0.4, 2.0, True),
)


@dataclass
class _Memory:
    """What a variant advised last."""

    plan: Plan | None = None
    stops: int = -1
    status: str = ""


@dataclass
class _Advice:
    at: datetime
    plans: dict[str, Plan]


@dataclass
class _Lap:
    """One lap of one car: the advice given on it."""

    driver_id: str
    lap: int
    deadline: datetime
    before: dict[str, Plan]
    advice: list[_Advice] = field(default_factory=list)


@dataclass
class _Race:
    """Everything needed to walk through one race."""

    ctx: EvaluationContext
    forecaster: StopForecaster
    calibration: WindowCalibration
    config: DecisionConfig
    variants: tuple[Variant, ...]
    event_id: str
    total: int
    rows: pl.DataFrame


def chosen_on(rows: pl.DataFrame, total: int) -> int:
    """The lap whose order decides which cars are scored.

    A feature row of lap ``n + 1`` describes the end of lap ``n``. When the source lacks that
    lap, the next one it has is used.

    Raises:
        LookupError: when the race has no laps from there on.
    """
    wanted = max(3, int(CHOSEN_AT * total))
    known = [lap - 1 for lap in rows["lap"].unique().to_list() if lap > wanted]
    if not known:
        raise LookupError(f"no laps after lap {wanted}")
    return int(min(known))


def followed(race: _Race, places: Sequence[int]) -> list[str]:
    """The cars at ``places`` early in the race that finished it."""
    results = race.ctx.planner.inputs.results.filter(
        (pl.col("event_id") == race.event_id)
        & ~pl.col("dnf").fill_null(True)
        & pl.col("position").is_not_null()
    )
    finished = set(results["driver_id"].to_list())
    early = snapshot_from_features(race.rows, chosen_on(race.rows, race.total), race.total)
    return [c.driver_id for c in early.cars if c.position in places and c.driver_id in finished]


def _compare(
    race: _Race, snapshot: RaceSnapshot, laps: pl.DataFrame, driver: str, memory: Any
) -> tuple[dict[str, Plan], dict[str, bool]]:
    """Every variant's plan from one set of simulations, and whether it is a flip."""
    ctx, config = race.ctx, race.config.optimiser
    planner = replace(ctx.planner, pace_laps=laps)
    setup = with_stop_policy(
        planner_setup(planner, snapshot, {}), ctx.policy.curve(snapshot.total_laps), driver
    )
    optimiser, car = Optimiser(setup, driver, config), snapshot.car(driver)
    met, status = car.compound_rule_met, condition(snapshot.track_status)
    rules = {v.name: v for v in race.variants}
    planned: dict[str, Plan | None] = {}
    previous: dict[str, Plan | None] = {}
    for name, last in memory.items():
        plan = None
        if last.plan is not None and last.stops == car.stops:
            age = optimiser.state.tyre_age[optimiser.k]
            fitted = setup.cars[optimiser.k].strategy[0].compound
            lap, total, limits = snapshot.lap, snapshot.total_laps, config.stint_limits
            plan = carried(last.plan, lap, total, fitted, age, met, limits)
        planned[name] = plan
        rule = rules.get(name)
        kept = rule is not None and (rule.through or last.status == status)
        previous[name] = plan if kept else None
    finalists = optimiser.finalists(optimiser.candidates(met))
    extra = [p for p in previous.values() if p is not None and p not in finalists]
    found = optimiser.compare(list(dict.fromkeys([*finalists, *extra])))
    plans, flips = {}, {}
    for name, last in memory.items():
        rule = rules.get(name, Variant(0.0, 0.0, False))
        plan = found.choice(previous[name], finalists, rule.margin, rule.z)
        before = planned[name]
        flips[name] = before is not None and (
            stops_next(before, snapshot.lap) != stops_next(plan, snapshot.lap)
        )
        plans[name] = plan
        last.plan, last.stops, last.status = plan, car.stops, status
    return plans, flips


def _threats(
    race: _Race, feed: RaceFeed, snapshot: RaceSnapshot, laps: pl.DataFrame, driver: str
) -> list[dict[str, Any]]:
    """The numbers an undercut alert about each car close behind ``driver`` is based on."""
    me = snapshot.car(driver)
    if snapshot.track_status != "green" or me.in_pit:
        return []
    ctx, window = race.ctx.planner, WindowConfig()
    behind = [
        c
        for c in snapshot.cars
        if 0 < c.race_time_s - me.race_time_s <= window.max_gap_s and not c.in_pit
    ]
    if not behind:
        return []
    bundle, known = ctx.bundle, feed.table().filter(pl.col("lap") <= snapshot.lap + 1)
    setup = mid_race_setup(
        snapshot,
        ctx.pace,
        ctx.pace.current(laps.filter(pl.col("lap") <= snapshot.lap)),
        usual_plans(ctx, snapshot),
        bundle.calibration,
        bundle.pit,
        bundle.hazard,
        bundle.overtake.pass_curve(snapshot.circuit_id),
        bundle.start,
        stop_spread=ctx.stop_spread,
    )
    evaluator = PitWindowEvaluator(setup, ctx.response, window, race.calibration)
    offset = offset_so_far(race.forecaster.policy, known, snapshot.lap, snapshot.total_laps)
    out = []
    for car in behind:
        after = next((c for c in snapshot.cars if c.position == car.position + 1), None)
        covered = (
            after is not None
            and after.in_pit
            and after.interval_s is not None
            and after.interval_s < COVER_GAP_S
        )
        forecast = race.forecaster.forecast(
            CarSituation(
                lap=snapshot.lap,
                total_laps=snapshot.total_laps,
                compound=car.compound,
                age=car.tyre_age,
                stops=car.stops,
                need=not car.compound_rule_met,
                status="green",
                covered=covered,
            ),
            offset,
        )
        options = evaluator.undercut(car.driver_id, driver).options
        chance = max((o.p_gain for o in options), default=None)
        out.append(
            {
                "event_id": race.event_id,
                "lap": snapshot.lap,
                "driver_id": driver,
                "rival": car.driver_id,
                "gap_s": car.race_time_s - me.race_time_s,
                "p_undercut": chance,
                **{f"p_stop_{h}": forecast.within(h) for h in HORIZONS},
                **_stopped(race.rows, car.driver_id, snapshot.lap),
            }
        )
    return out


def _stopped(rows: pl.DataFrame, driver: str, lap: int) -> dict[str, bool | None]:
    """Whether the car really stopped within so many laps (``None``: it did not go on)."""
    later = rows.filter((pl.col("driver_id") == driver) & (pl.col("lap") > lap)).sort("lap")
    stops = later.filter(pl.col("label_is_pit_in_lap").fill_null(False))["lap"].to_list()
    last = int(later["lap"].max() or lap)  # type: ignore[arg-type]
    out: dict[str, bool | None] = {}
    for h in HORIZONS:
        stopped = bool(stops) and stops[0] <= lap + h and stops[0] < last
        out[f"stopped_{h}"] = True if stopped else (None if last < lap + h else False)
    return out


def walk(race: _Race, engine: Engine) -> tuple[list[_Lap], list[dict[str, Any]], list[Any]]:
    """Play the race once: advice per lap, undercut moments, and every flip decision."""
    rows, total, event_id = race.rows, race.total, race.event_id
    advised, watched = followed(race, ADVICE_PLACES), followed(race, ALERT_PLACES)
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
    watchers = {d: Watcher((d,)) for d in dict.fromkeys([*advised, *watched])}
    names = [FRESH, *(v.name for v in race.variants)]
    memory = {d: {n: _Memory() for n in names} for d in advised}
    laps: dict[str, _Lap] = {}
    out: list[_Lap] = []
    threats: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []

    def advise(driver: str, now: datetime) -> None:
        entry = laps.get(driver)
        if entry is None or entry.lap >= total - LAST_LAPS:
            return
        table = feed.table()
        try:
            snapshot = snapshot_on_time(
                table, driver, total, now, feed.track_status(), feed.retired()
            )
        except LookupError:
            return
        if snapshot.track_status == "red" or snapshot.car(driver).in_pit:
            return
        prepared = prepare_pace_laps(table.lazy()).laps
        try:
            plans, flips = _compare(race, snapshot, prepared, driver, memory[driver])
        except (LookupError, ValueError):
            return
        entry.advice.append(_Advice(now, plans))
        about = {"event_id": event_id, "driver_id": driver, "lap": entry.lap}
        decisions.append({**about, "status": snapshot.track_status, **flips})

    for moment, group in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        for driver, watcher in watchers.items():
            if watcher.due is not None and watcher.due < moment:
                due = watcher.due
                watcher.take(completed=False)
                if driver in memory:
                    advise(driver, due)
        batch = list(group)
        feed.apply(batch, moment)
        for driver, watcher in watchers.items():
            if not watcher.observe(feed.state, feed.track_status(), batch, moment):
                continue
            watcher.take(completed=True)
            lap = watcher.lap
            if driver in memory and (driver, lap + 1) in crossings:
                held = laps.get(driver)
                before = held.advice[-1].plans if held is not None and held.advice else {}
                deadline = crossings[(driver, lap + 1)] - ACT_WITHIN
                laps[driver] = _Lap(driver, lap, deadline, before)
                out.append(laps[driver])
                advise(driver, moment)
            if driver in watched and 3 <= lap < total - LAST_LAPS:
                table = feed.table()
                try:
                    snapshot = snapshot_on_time(
                        table, driver, total, moment, feed.track_status(), feed.retired()
                    )
                    prepared = prepare_pace_laps(table.lazy()).laps
                    threats.extend(_threats(race, feed, snapshot, prepared, driver))
                except (LookupError, ValueError):
                    continue
    return out, threats, decisions


def _in_force(lap: _Lap, name: str, delay: timedelta) -> Plan | None:
    """The plan advised when our car could last be called in on this lap."""
    given = [a for a in lap.advice if a.at + delay <= lap.deadline]
    return given[-1].plans[name] if given else lap.before.get(name)


def score_race(race: _Race, engine: Engine) -> dict[str, list[dict[str, Any]]]:
    """Costs per lap, flips per decision and undercut moments of one race."""
    laps, threats, decisions = walk(race, engine)
    red = race.rows.filter(pl.col("label_track_status_worst") == "red")["lap"]
    after = int(red.max()) if red.len() else 0  # type: ignore[arg-type]
    hindsight = race.ctx.hindsight[int(race.event_id[:4])]
    names = [FRESH, *(v.name for v in race.variants)]
    costs = []
    for entry in laps:
        if entry.lap <= after or not entry.advice:
            continue
        chosen: dict[str, Plan] = {}
        world = None
        try:
            for name in names:
                for label, delay in (("", timedelta(0)), (" late", DELAY)):
                    plan = _in_force(entry, name, delay)
                    if plan is None:
                        raise LookupError("no advice in time")
                    # A plan from the lap before may contain a stop that is overdue.
                    late = tuple(
                        (max(lap, entry.lap + 1 + i), c) for i, (lap, c) in enumerate(plan)
                    )
                    chosen[name + label] = late
            distinct = list(dict.fromkeys(chosen.values()))
            points = dict.fromkeys(distinct, 0.0)
            if len(distinct) > 1:
                world = replay_setup(hindsight, race.rows, race.event_id, entry.lap, race.total)
                played = _play(world, entry.driver_id, distinct, race.config)
                means = points_of(played).mean(axis=1)
                points = dict(zip(distinct, map(float, means), strict=True))
        except (LookupError, ValueError):
            continue
        base = points[chosen[FRESH]]
        costs.append(
            {
                "event_id": race.event_id,
                "driver_id": entry.driver_id,
                "lap": entry.lap,
                **{n: points[p] - base for n, p in chosen.items()},
                **{f"{n} differs": p != chosen[FRESH] for n, p in chosen.items()},
            }
        )
    return {"costs": costs, "flips": decisions, "threats": threats}


_WORKER: dict[str, Any] = {}


def _start_worker(*shared: Any) -> None:
    ctx, forecaster, calibration, config, variants = shared
    # The results do not depend on the threads; processes need far more memory than threads.
    threads = max(1, (os.cpu_count() or 1) // config.workers)
    optimiser = replace(config.optimiser, threads=threads)
    _WORKER["shared"] = (
        ctx,
        forecaster,
        calibration,
        replace(config, optimiser=optimiser),
        variants,
    )
    _WORKER["engine"] = create_engine_from_settings()


def _work(event_id: str) -> dict[str, list[dict[str, Any]]]:
    ctx, forecaster, calibration, config, variants = _WORKER["shared"]
    rows = ctx.planner.features.filter(pl.col("session_id") == f"{event_id}-R")
    total = race_distance(ctx.planner, event_id)
    race = _Race(ctx, forecaster, calibration, config, variants, event_id, total, rows)
    return score_race(race, _WORKER["engine"])


def raised(threats: pl.DataFrame, config: AlertConfig) -> pl.DataFrame:
    """The moments at which an undercut alert is raised, repeats left out.

    Same rule as :class:`~apex.recommendation.alerts.AlertBook`: open while it applies, then
    at rest for a few laps.
    """
    keep = []
    for _, part in threats.sort("event_id", "driver_id", "rival", "lap").group_by(
        "event_id", "driver_id", "rival", maintain_order=True
    ):
        open_, ended, last = False, -REST_LAPS, None
        for row in part.iter_rows(named=True):
            lap = row["lap"]
            if open_ and last is not None and lap > last + 1:
                open_, ended = False, last + 1
            holds = (
                row["p_undercut"] is not None
                and row["p_undercut"] >= config.threat_undercut
                and row[f"p_stop_{config.threat_laps}"] >= config.threat_stop
            )
            new = holds and not open_ and lap >= ended + REST_LAPS
            if open_ and not holds:
                open_, ended = False, lap
            open_, last = open_ or new, lap
            keep.append(new)
    ordered = threats.sort("event_id", "driver_id", "rival", "lap")
    return ordered.filter(pl.Series(keep, dtype=pl.Boolean))


def summarise_threats(threats: pl.DataFrame, config: AlertConfig) -> dict[str, Any]:
    """How often the rival stopped soon after an alert, against usual."""
    outcome = f"stopped_{config.threat_laps}"
    known = threats.filter(pl.col(outcome).is_not_null())
    alerts = raised(threats, config).filter(pl.col(outcome).is_not_null())
    usual = float(known[outcome].cast(pl.Float64).mean() or 0.0)  # type: ignore[arg-type]
    if alerts.is_empty():
        return {"moments": known.height, "usual": round(usual, 4), "alerts": 0, "met": False}
    hit = alerts[outcome].cast(pl.Float64).to_numpy()
    low, high = _difference_interval(known, alerts, outcome)
    lift = float(hit.mean()) / usual
    stops = known.filter(pl.col(outcome)).height
    return {
        "moments": known.height,
        "usual": round(usual, 4),
        "alerts": alerts.height,
        "stopped_after_alert": round(float(hit.mean()), 4),
        "lift": round(lift, 3),
        "difference90": [round(low, 4), round(high, 4)],
        "moments_before_a_stop": stops,
        "met": lift >= MIN_LIFT and low > 0,
    }


def _difference_interval(
    known: pl.DataFrame, alerts: pl.DataFrame, outcome: str, draws: int = 4000
) -> tuple[float, float]:
    """Bootstrap interval of the difference of both rates, resampling whole races."""
    names = sorted(set(known["event_id"].to_list()))

    def counts(table: pl.DataFrame) -> np.ndarray:
        by = {
            str(e): (float(p[outcome].sum()), p.height) for (e,), p in table.group_by("event_id")
        }
        return np.array([by.get(n, (0.0, 0)) for n in names], dtype=float)

    a, b = counts(alerts), counts(known)
    pick = np.random.default_rng(7).integers(0, len(names), (draws, len(names)))
    sa, sb = a[pick].sum(axis=1), b[pick].sum(axis=1)
    ok = sa[:, 1] > 0
    difference = sa[ok, 0] / sa[ok, 1] - sb[ok, 0] / sb[ok, 1]
    low, high = np.quantile(difference, [0.05, 0.95])
    return float(low), float(high)


def summarise_advice(
    costs: pl.DataFrame, flips: pl.DataFrame, names: Sequence[str]
) -> dict[str, Any]:
    """Flips, cost of steadiness and cost of the delay, per variant."""

    def cost(a: str, b: str) -> dict[str, Any]:
        difference = (costs[a] - costs[b]).to_numpy()
        low, high = clustered_interval(difference, costs["event_id"].to_numpy())
        changed = difference != 0
        return {
            "points": round(float(difference.mean()), 4),
            "interval90": [round(low, 4), round(high, 4)],
            "differ": round(float(changed.mean()), 4),
            "points_where_different": round(float(difference[changed].mean()), 4)
            if changed.any()
            else None,
        }

    out: dict[str, Any] = {
        "laps": costs.height,
        "decisions": flips.height,
        "races": costs["event_id"].n_unique(),
    }
    base = int(flips[FRESH].sum())
    for name in names:
        mine = int(flips[name].sum())
        out[name] = {
            "flips": mine,
            "fewer_flips": round(1 - mine / max(base, 1), 4),
            "against_fresh": cost(name, FRESH),
            "delay": cost(f"{name} late", name),
        }
    return out


def check_targets(
    advice: Mapping[str, Any], threats: Mapping[str, Any], name: str
) -> dict[str, dict[str, Any]]:
    """The targets of the Milestone 19 plan that need no live feed."""
    mine = advice[name]
    return {
        "fewer_flips": {
            "met": mine["fewer_flips"] >= MIN_FEWER_FLIPS,
            "value": mine["fewer_flips"],
            "reference": round(MIN_FEWER_FLIPS, 3),
        },
        "steadiness_cost": {
            "met": mine["against_fresh"]["points"] >= -MAX_LOSS,
            "value": mine["against_fresh"]["points"],
            "reference": -MAX_LOSS,
        },
        "delay_cost": {
            "met": mine["delay"]["points"] >= -MAX_LOSS,
            "value": mine["delay"]["points"],
            "reference": -MAX_LOSS,
        },
        "undercut_alerts": {
            "met": threats["met"],
            "value": threats.get("lift"),
            "reference": MIN_LIFT,
        },
    }


def fit_calibration(engine: Engine, data_dir: Path, log: Log) -> WindowCalibration:
    """The undercut calibration from the design seasons."""
    return WindowCalibration().fit(
        cross_season_scores(engine, data_dir, CALIBRATION_SEASONS, log=log)
    )


def run_advice_evaluation(
    engine: Engine,
    data_dir: Path,
    config: DecisionConfig,
    variants: Sequence[Variant],
    alerts: AlertConfig,
    log: Log = print,
) -> tuple[dict[str, Any], dict[str, pl.DataFrame]]:
    """Score the test seasons: ``(report, tables)``.

    Raises:
        ValueError: when a season is both trained on and tested.
    """
    if set(config.train_seasons) & set(config.test_seasons):
        raise ValueError("training and test seasons overlap")
    log("fitting the undercut calibration")
    calibration = fit_calibration(engine, data_dir, log)
    ctx = prepare_evaluation(engine, data_dir, config, log)
    rates = NeutralRates.fit(load_stop_rows(data_dir, config.train_seasons))
    forecaster = StopForecaster(ctx.policy, rates)
    races = [e for e in dry_races(ctx, config) if e not in SPECIAL_RULES]
    log(f"scoring {len(races)} races with {config.workers} worker(s)")
    shared = (ctx, forecaster, calibration, config, tuple(variants))
    tables: dict[str, list[dict[str, Any]]] = {"costs": [], "flips": [], "threats": []}
    with ProcessPoolExecutor(config.workers, None, _start_worker, shared) as pool:
        for event_id, part in zip(races, pool.map(_work, races), strict=True):
            log(f"{event_id}: {len(part['flips'])} decisions, {len(part['threats'])} moments")
            for name, found in part.items():
                tables[name].extend(found)
    frames = {k: pl.DataFrame(v, infer_schema_length=None) for k, v in tables.items()}
    names = [v.name for v in variants]
    return {
        "label": "HYPOTHETICAL: costs are simulated in a replay world",
        "train_seasons": list(config.train_seasons),
        "test_seasons": list(config.test_seasons),
        "delay_s": DELAY.total_seconds(),
        "advice": summarise_advice(frames["costs"], frames["flips"], names),
        "undercut_alerts": summarise_threats(frames["threats"], alerts),
    }, frames


__all__ = [
    "DELAY",
    "FRESH",
    "VARIANTS",
    "Variant",
    "check_targets",
    "raised",
    "run_advice_evaluation",
    "summarise_advice",
    "summarise_threats",
]
