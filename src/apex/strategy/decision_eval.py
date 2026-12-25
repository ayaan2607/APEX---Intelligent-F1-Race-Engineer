"""Evaluation of the stop policy and the optimiser on real races (decision X5).

Every model the optimiser uses is fitted on the training seasons only.

**Forecasts** (:func:`score_forecasts`). The race is rebuilt at 20, 40, 60 and 80 %
of the distance and simulated to the flag with rivals' stops from the stop policy,
from the circuit's usual plan, and (an oracle) as they really happened. The median
finishing positions are compared with the result and with the running order.

**Decisions** (:func:`score_decisions`). At 20, 40 and 60 % distance, and at the first
lap of each neutralisation, the optimiser decides for the cars at fixed places
(:data:`FOCUS_PLACES`). Three plans for that car are then played out in a *replay
world*: the optimiser's, the circuit's usual plan and the team's real stops. In that
world the rivals' stops, the neutralisations and the retirements are the real ones
and the pace, tyre, pit-loss and overtaking parameters are fitted on the test
season with hindsight, so it is not the model the optimiser planned with.

The outcomes of the replay world are still **simulated**: HYPOTHETICAL, never
evidence that a team would really have scored more. Rivals do not react to the
focus car's changed stops. Each decision is scored once as a whole plan; the
optimiser is not called again later in the race, unless ``DecisionConfig.replan`` lets it
decide again when a safety car or VSC comes out (:mod:`apex.strategy.replanning`).

Left out: wet races, decisions with a red flag still to come (a free tyre change),
focus cars that did not finish, and races with extra tyre rules
(:data:`SPECIAL_RULES`).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.models.protocols import StopCurve
from apex.models.start import rps
from apex.models.stop_forecast import race_curve
from apex.models.stop_policy import StopPolicy
from apex.models.stop_registry import load_stop_rows
from apex.models.undercut_data import wet_sessions
from apex.simulation.engine import GREEN, SC, VSC, RaceSetup, Stint, simulate
from apex.simulation.evaluation import actual_positions
from apex.simulation.setup import plan_for
from apex.simulation.snapshot import (
    NEUTRAL,
    RaceSnapshot,
    future_stops,
    mid_race_setup,
    remaining_plan,
    snapshot_from_features,
    with_stop_policy,
)
from apex.strategy.backtest import BacktestConfig, BacktestContext, prepare
from apex.strategy.optimiser import (
    Optimiser,
    OptimiserConfig,
    carried,
    plan_time,
    points_of,
    race_context,
)
from apex.strategy.replanning import Judge, play

Log = Callable[[str], None]
FRACTIONS = (0.2, 0.4, 0.6, 0.8)
DECISION_FRACTIONS = (0.2, 0.4, 0.6)
FOCUS_PLACES = (1, 3, 6, 9, 12, 15)
SPECIAL_RULES = {
    "2023-17": "Qatar 2023: stints limited to 18 laps",
    "2025-08": "Monaco 2025: two stops required",
    "2025-23": "Qatar 2025: stints limited to 25 laps",
    "2026-22": "Qatar 2026: stints limited to 27 laps",
}
STABLE_REGRET = 0.25
"""Objective points a changed assumption may cost before a choice counts as unstable."""
WHOLE_RACE = 10_000
Plan = tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class DecisionConfig:
    """Seasons and settings of the evaluation.

    Attributes:
        until: The planner learns only from races before this one, so the tested season
            may also be a training season. ``None``: whole seasons.
        replay_until: The replay world is fitted only on races before this one. Keeps
            races out that must stay unseen. ``None``: the whole tested season.
    """

    train_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    iterations: int = 500
    seed: int = 7
    optimiser: OptimiserConfig = field(default_factory=OptimiserConfig)
    workers: int = 1
    events: tuple[str, ...] | None = None
    learn_from_race: bool = False
    """Shift rivals' stop chances by what the race has shown so far. Off: on 2023-2024 it
    changed neither the forecasts nor the decisions (decision C2)."""
    until: str | None = None
    replay_until: str | None = None
    replan: bool = False
    """Our car decides again in the replay when a safety car or VSC comes out (X12)."""


@dataclass
class EvaluationContext:
    """Planner models (training seasons) and replay-world models (test season)."""

    planner: BacktestContext
    policy: StopPolicy
    hindsight: dict[int, BacktestContext]
    wet: frozenset[str]


def prepare_evaluation(
    engine: Engine,
    data_dir: Path,
    config: DecisionConfig,
    log: Log = print,
    decisions: bool = True,
) -> EvaluationContext:
    """Fit the planner's models, and the replay world's when decisions are scored."""
    log(f"fitting the planner's models on {list(config.train_seasons)}")
    planner = prepare(
        engine,
        data_dir,
        BacktestConfig(
            train_seasons=config.train_seasons,
            test_seasons=config.test_seasons,
            until=config.until,
        ),
        lambda _: None,
    )
    stops = load_stop_rows(data_dir, config.train_seasons)
    if config.until is not None:
        stops = stops.filter(pl.col("event_id") < config.until)
    policy = StopPolicy().fit(stops)
    hindsight = {}
    for season in config.test_seasons if decisions else ():
        log(f"fitting the replay world on {season}")
        one = BacktestConfig(
            train_seasons=(season,), test_seasons=(season,), until=config.replay_until
        )
        hindsight[season] = prepare(engine, data_dir, one, lambda _: None)
    return EvaluationContext(planner, policy, hindsight, frozenset(wet_sessions(planner.features)))


def dry_races(ctx: EvaluationContext, config: DecisionConfig) -> list[str]:
    """Test races without a wet-weather tyre."""
    sessions = sorted(set(ctx.planner.features["session_id"].to_list()) - ctx.wet)
    races = [s.removesuffix("-R") for s in sessions]
    return [e for e in races if config.events is None or e in config.events]


def race_distance(ctx: BacktestContext, event_id: str) -> int:
    """Laps of the winner."""
    rows = ctx.inputs.results.filter(pl.col("event_id") == event_id)["race_laps"].drop_nulls()
    if rows.is_empty():
        raise LookupError(f"no race distance for {event_id}")
    return int(rows.max())  # type: ignore[arg-type]


def usual_plans(
    ctx: BacktestContext, snapshot: RaceSnapshot, neutral_window: int = 0
) -> dict[str, tuple[Stint, ...]]:
    """What is left of the circuit's usual plan for each car.

    With ``neutral_window``, a stop due within that many laps is made at once when
    the snapshot is under a safety car or VSC (any team would).
    """
    calibration = ctx.bundle.calibration
    fractions = calibration.strategies.get(snapshot.circuit_id, calibration.default_strategy)
    plan = plan_for(fractions, snapshot.total_laps)
    out = {}
    for car in snapshot.cars:
        stints = list(remaining_plan(car, plan, snapshot.lap, snapshot.total_laps))
        neutral = NEUTRAL.get(snapshot.track_status, GREEN) != GREEN
        if neutral and len(stints) > 1 and stints[1].lap <= snapshot.lap + neutral_window:
            stints[1] = replace(stints[1], lap=snapshot.lap + 1)
        out[car.driver_id] = tuple(stints)
    return out


def planner_setup(
    ctx: BacktestContext, snapshot: RaceSnapshot, plans: dict[str, tuple[Stint, ...]]
) -> RaceSetup:
    """The race as the planner sees it: models of earlier seasons, laps so far."""
    laps = ctx.pace_laps.filter(
        (pl.col("session_id") == snapshot.session_id) & (pl.col("lap") <= snapshot.lap)
    )
    return mid_race_setup(
        snapshot,
        ctx.pace,
        ctx.pace.current(laps),
        plans,
        ctx.bundle.calibration,
        ctx.bundle.pit,
        ctx.bundle.hazard,
        ctx.bundle.overtake.pass_curve(snapshot.circuit_id),
        ctx.bundle.start,
        stop_spread=ctx.stop_spread,
    )


def neutral_schedule(rows: pl.DataFrame, total_laps: int) -> tuple[int, ...]:
    """The status most cars saw on each lap (0 green, 1 safety car, 2 VSC)."""
    out = [GREEN] * (total_laps + 1)
    for (lap,), part in rows.group_by("lap"):
        seen = part["label_track_status_worst"].drop_nulls()
        if seen.len() and 1 <= int(lap) <= total_laps:
            status = str(seen.mode().sort()[0])
            out[int(lap)] = NEUTRAL.get(status, GREEN)
    return tuple(out)


def replay_setup(
    ctx: BacktestContext, rows: pl.DataFrame, event_id: str, lap: int, total_laps: int
) -> RaceSetup:
    """The replay world at the end of ``lap`` (see the module docstring)."""
    stops = ctx.inputs.strategies.filter(pl.col("event_id") == event_id)
    fitted = {
        str(d): str(c)
        for d, c in stops.filter(pl.col("lap") == lap)
        .select("driver_id", "compound")
        .drop_nulls()
        .iter_rows()
    }
    snapshot = snapshot_from_features(rows, lap, total_laps, fitted)
    whole = replace(ctx.pace, race_window=WHOLE_RACE)
    laps = ctx.pace_laps.filter(pl.col("session_id") == snapshot.session_id)
    plans = {
        c.driver_id: future_stops(ctx.inputs.strategies, event_id, c, lap, total_laps)
        for c in snapshot.cars
    }
    bundle = ctx.bundle
    setup = mid_race_setup(
        snapshot,
        whole,
        whole.current(laps),
        plans,
        bundle.calibration,
        bundle.pit,
        bundle.hazard,
        bundle.overtake.pass_curve(snapshot.circuit_id),
        bundle.start,
        stop_spread=ctx.stop_spread,
    )
    results = ctx.inputs.results.filter(pl.col("event_id") == event_id)
    out = {
        str(d): int(n)
        for d, n in results.filter(pl.col("dnf")).select("driver_id", "laps").drop_nulls().rows()
    }
    cars = tuple(
        replace(c, reacts=False, pace_sd_pct=0.0, retire_lap=out.get(c.driver_id))
        for c in setup.cars
    )
    return replace(
        setup,
        cars=cars,
        retire_per_lap=0.0,
        neutral_schedule=neutral_schedule(rows, total_laps),
    )


def _stints(current: Stint, plan: Plan) -> tuple[Stint, ...]:
    return (current, *(Stint(lap, c) for lap, c in plan))


def _plan(stints: Sequence[Stint]) -> Plan:
    return tuple((s.lap, s.compound) for s in stints[1:])


def decision_laps(rows: pl.DataFrame, total_laps: int) -> list[tuple[int, str]]:
    """``(lap, kind)``: fixed fractions, and the first lap of each neutralisation.

    No decision is taken in the last five laps or with a red flag still to come.
    """
    status = neutral_schedule(rows, total_laps)
    red = rows.filter(pl.col("label_track_status_worst") == "red")["lap"]
    after = int(red.max()) if red.len() else 0  # type: ignore[arg-type]
    laps = {
        lap: "neutral"
        for lap in range(3, total_laps - 5)
        if status[lap] in (SC, VSC) and status[lap - 1] == GREEN
    }
    for fraction in DECISION_FRACTIONS:
        laps.setdefault(int(total_laps * fraction), "scheduled")
    return sorted((lap, kind) for lap, kind in laps.items() if lap > after)


def _curve(
    ctx: EvaluationContext, config: DecisionConfig, rows: pl.DataFrame, lap: int, total: int
) -> StopCurve:
    """Rivals' stop chances as known at the end of ``lap``."""
    if not config.learn_from_race:
        return ctx.policy.curve(total)
    return race_curve(ctx.policy, rows, lap, total)


def planner_judge(
    ctx: EvaluationContext, config: DecisionConfig, rows: pl.DataFrame, driver: str
) -> Judge:
    """The planner as it decides again in a replay: the plan driven stays unless clearly beaten."""

    def decide(snapshot: RaceSnapshot, plan: Plan) -> Plan:
        planner, car = ctx.planner, snapshot.car(driver)
        setup = with_stop_policy(
            planner_setup(planner, snapshot, usual_plans(planner, snapshot)),
            _curve(ctx, config, rows, snapshot.lap, snapshot.total_laps),
            driver,
        )
        optimiser = Optimiser(setup, driver, config.optimiser)
        previous = carried(
            plan,
            snapshot.lap,
            snapshot.total_laps,
            car.compound,
            car.tyre_age,
            car.compound_rule_met,
            config.optimiser.stint_limits,
        )
        finalists = optimiser.finalists(optimiser.candidates(car.compound_rule_met))
        extra = [previous] if previous is not None and previous not in finalists else []
        return optimiser.compare([*finalists, *extra]).choice(previous, finalists)

    return decide


def score_race_decisions(
    ctx: EvaluationContext, config: DecisionConfig, event_id: str
) -> tuple[list[dict[str, Any]], list[str]]:
    """Every decision of one race: ``(rows, skipped)``."""
    planner, season = ctx.planner, int(event_id[:4])
    hindsight = ctx.hindsight[season]
    total = race_distance(planner, event_id)
    rows = planner.features.filter(pl.col("session_id") == f"{event_id}-R")
    finished = set(
        planner.inputs.results.filter(
            (pl.col("event_id") == event_id)
            & ~pl.col("dnf").fill_null(True)
            & pl.col("position").is_not_null()
        )["driver_id"].to_list()
    )
    out: list[dict[str, Any]] = []
    skipped: list[str] = []
    for lap, kind in decision_laps(rows, total):
        try:
            world = replay_setup(hindsight, rows, event_id, lap, total)
            places = snapshot_from_features(rows, lap, total)
        except (LookupError, ValueError) as error:
            skipped.append(f"{event_id} lap {lap}: {error}")
            continue
        for car in (c for c in places.cars if c.position in FOCUS_PLACES):
            if car.driver_id not in finished:
                continue
            try:
                out.append(
                    _score_decision(ctx, config, event_id, lap, kind, rows, world, car.driver_id)
                )
            except (LookupError, ValueError) as error:
                skipped.append(f"{event_id} lap {lap} {car.driver_id}: {error}")
    return out, skipped


def _score_decision(
    ctx: EvaluationContext,
    config: DecisionConfig,
    event_id: str,
    lap: int,
    kind: str,
    rows: pl.DataFrame,
    world: RaceSetup,
    driver: str,
) -> dict[str, Any]:
    planner, total = ctx.planner, world.laps
    k = [c.driver_id for c in world.cars].index(driver)
    current = world.cars[k].strategy[0]
    # A team knows which tyres it has just fitted; rivals' are assumed.
    snapshot = snapshot_from_features(rows, lap, total, {driver: current.compound})
    car = snapshot.car(driver)
    plans = usual_plans(planner, snapshot)
    setup = with_stop_policy(
        planner_setup(planner, snapshot, plans), _curve(ctx, config, rows, lap, total), driver
    )
    start = time.perf_counter()
    optimiser = Optimiser(setup, driver, config.optimiser)
    decision = optimiser.decide(car.compound_rule_met, race_context(snapshot, driver))
    seconds = time.perf_counter() - start

    reaction = config.optimiser.reaction_laps
    usual = _plan(usual_plans(planner, snapshot, reaction)[driver])
    actual = _plan(world.cars[k].strategy)
    chosen = decision.chosen.plan
    length = 2 + max(len(chosen), len(usual), len(actual))
    row: dict[str, Any] = {
        "event_id": event_id,
        "lap": lap,
        "kind": kind,
        "driver_id": driver,
        "position": decision.position,
        "context": ", ".join(decision.context),
        "action": decision.action,
        "chosen": str(chosen),
        "usual": str(usual),
        "actual": str(actual),
        "predicted_points": decision.chosen.points,
        "predicted_position": decision.chosen.position,
        "ties": len(decision.ties),
        "seconds": seconds,
        "checks": len(decision.sensitivity),
        "stable": sum(c.regret <= STABLE_REGRET for c in decision.sensitivity),
        "flips": ", ".join(c.name for c in decision.sensitivity if c.flips),
    }
    result = actual_positions(planner.inputs.results, event_id, [c.driver_id for c in world.cars])
    row["real_position"] = int(result[k])
    for name, plan, reacts in (
        ("chosen", chosen, True),
        ("usual", usual, True),
        ("actual", actual, False),
    ):
        if config.replan and reacts:
            position = play(
                world,
                rows,
                driver,
                plan,
                frozenset(car.used),
                planner_judge(ctx, config, rows, driver),
                config.iterations,
                config.seed,
            ).position
        else:
            stints = _stints(current, plan)
            pad = tuple(
                Stint(WHOLE_RACE + i, stints[-1].compound) for i in range(length - len(stints))
            )
            cars = list(world.cars)
            cars[k] = replace(cars[k], strategy=stints + pad, reacts=reacts)
            position = simulate(
                replace(world, cars=tuple(cars), sc_pit_window=reaction),
                config.iterations,
                config.seed,
            ).position[:, k]
        row[f"points_{name}"] = float(points_of(position).mean())
        row[f"position_{name}"] = float(position.mean())
        if name != "actual":
            tyre, pit = plan_time(world, k, plan)
            row[f"time_{name}"] = tyre + pit
    return row


_WORKER: dict[str, Any] = {}


def _start_worker(ctx: EvaluationContext, config: DecisionConfig) -> None:
    _WORKER["ctx"], _WORKER["config"] = ctx, config


def _work(event_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    return score_race_decisions(_WORKER["ctx"], _WORKER["config"], event_id)


def score_decisions(
    ctx: EvaluationContext, config: DecisionConfig, log: Log = print
) -> tuple[pl.DataFrame, list[str]]:
    """Decisions of every dry race without special rules: ``(scores, skipped)``."""
    races = dry_races(ctx, config)
    skipped = [f"{e}: {SPECIAL_RULES[e]}" for e in races if e in SPECIAL_RULES]
    races = [e for e in races if e not in SPECIAL_RULES]
    log(f"scoring decisions of {len(races)} races with {config.workers} worker(s)")
    if config.workers > 1:
        with ProcessPoolExecutor(config.workers, None, _start_worker, (ctx, config)) as pool:
            parts = list(pool.map(_work, races))
    else:
        parts = [score_race_decisions(ctx, config, e) for e in races]
    rows = [r for part, _ in parts for r in part]
    skipped += [s for _, part in parts for s in part]
    return pl.DataFrame(rows, infer_schema_length=None), skipped


def score_forecasts(
    ctx: EvaluationContext, config: DecisionConfig, log: Log = print
) -> tuple[pl.DataFrame, list[str]]:
    """Mean position error and RPS per race and distance, for each kind of forecast."""
    planner = ctx.planner
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    races = dry_races(ctx, config)
    log(f"scoring mid-race forecasts of {len(races)} races")
    for event_id in races:
        total = race_distance(planner, event_id)
        features = planner.features.filter(pl.col("session_id") == f"{event_id}-R")
        for fraction in FRACTIONS:
            lap = int(total * fraction)
            try:
                snapshot = snapshot_from_features(features, lap, total)
            except LookupError as error:
                skipped.append(f"{event_id} lap {lap}: {error}")
                continue
            usual = planner_setup(planner, snapshot, usual_plans(planner, snapshot))
            known = {
                c.driver_id: future_stops(planner.inputs.strategies, event_id, c, lap, total)
                for c in snapshot.cars
            }
            setups = {
                "policy": with_stop_policy(usual, _curve(ctx, config, features, lap, total)),
                "usual": usual,
                "known": usual.with_strategies(known),
            }
            drivers = [c.driver_id for c in snapshot.cars]
            actual = actual_positions(planner.inputs.results, event_id, drivers)
            order = np.argsort(np.argsort([c.position for c in snapshot.cars])) + 1
            row: dict[str, Any] = {
                "event_id": event_id,
                "fraction": fraction,
                "mae_order": float(np.abs(order - actual).mean()),
            }
            for name, setup in setups.items():
                position = simulate(setup, config.iterations, config.seed).position
                row[f"mae_{name}"] = float(np.abs(np.median(position, axis=0) - actual).mean())
                row[f"rps_{name}"] = rps(position, actual)
            rows.append(row)
    return pl.DataFrame(rows, infer_schema_length=None), skipped


def clustered_interval(
    values: np.ndarray, groups: np.ndarray, level: float = 0.9, draws: int = 4000, seed: int = 7
) -> tuple[float, float]:
    """Bootstrap interval of the mean, resampling whole races."""
    names = np.unique(groups)
    sums = np.array([values[groups == g].sum() for g in names])
    counts = np.array([(groups == g).sum() for g in names])
    pick = np.random.default_rng(seed).integers(0, names.size, (draws, names.size))
    means = sums[pick].sum(axis=1) / counts[pick].sum(axis=1)
    low, high = np.quantile(means, [(1 - level) / 2, (1 + level) / 2])
    return float(low), float(high)


def _gain(scores: pl.DataFrame, a: str, b: str) -> dict[str, Any]:
    difference = (scores[f"points_{a}"] - scores[f"points_{b}"]).to_numpy()
    places = (scores[f"position_{b}"] - scores[f"position_{a}"]).to_numpy()
    low, high = clustered_interval(difference, scores["event_id"].to_numpy())
    return {
        "n": scores.height,
        "points": round(float(difference.mean()), 4),
        "interval90": [round(low, 4), round(high, 4)],
        "places": round(float(places.mean()), 4),
        "better": round(float(np.mean(difference > 0)), 4),
        "same": round(float(np.mean(difference == 0)), 4),
    }


def summarise_decisions(scores: pl.DataFrame) -> dict[str, Any]:
    """Points and places gained in the replay world, stability, speed and fidelity."""
    out: dict[str, Any] = {"decisions": scores.height, "races": scores["event_id"].n_unique()}
    for name, part in {
        "all": scores,
        **{str(k): p for (k,), p in scores.group_by("kind", maintain_order=True)},
    }.items():
        out[name] = {
            "chosen_vs_usual": _gain(part, "chosen", "usual"),
            "chosen_vs_actual": _gain(part, "chosen", "actual"),
            "usual_vs_actual": _gain(part, "usual", "actual"),
        }
    checks = int(scores["checks"].sum())
    out["stable_share"] = round(float(scores["stable"].sum()) / max(1, checks), 4)
    seconds = scores["seconds"].to_numpy()
    out["seconds"] = {
        "median": round(float(np.median(seconds)), 2),
        "max": round(float(seconds.max()), 2),
    }
    # How close the replay world comes to the result when the real stops are replayed.
    error = (scores["position_actual"] - scores["real_position"]).to_numpy()
    out["replay_world"] = {
        "position_mae": round(float(np.abs(error).mean()), 3),
        "position_bias": round(float(error.mean()), 3),
    }
    return out


def summarise_forecasts(scores: pl.DataFrame) -> dict[str, dict[str, float]]:
    """Mean scores per distance."""
    return {
        str(fraction): {
            c: round(float(part[c].mean()), 4)  # type: ignore[arg-type]
            for c in part.columns
            if c.startswith(("mae_", "rps_"))
        }
        for (fraction,), part in scores.sort("fraction").group_by("fraction", maintain_order=True)
    }


def check_targets(
    forecasts: dict[str, dict[str, float]], decisions: dict[str, Any], seconds: float | None
) -> dict[str, dict[str, Any]]:
    """The targets declared before the 2025 run: met or not, with the numbers."""
    out: dict[str, dict[str, Any]] = {}
    for fraction, row in forecasts.items():
        limit = 0.05 if float(fraction) >= 0.8 else 0.0
        out[f"forecast/{fraction}"] = {
            "met": row["mae_policy"] < row["mae_order"]
            if limit == 0.0
            else row["mae_policy"] <= row["mae_order"] + limit,
            "value": row["mae_policy"],
            "reference": row["mae_order"],
        }
    if decisions:
        gain = decisions["all"]["chosen_vs_usual"]
        out["decisions_beat_usual"] = {
            "met": gain["interval90"][0] > 0,
            "value": gain["points"],
            "reference": gain["interval90"],
        }
        out["stability"] = {
            "met": decisions["stable_share"] >= 0.8,
            "value": decisions["stable_share"],
            "reference": 0.8,
        }
    if seconds is not None:
        out["speed"] = {"met": seconds < 5.0, "value": round(seconds, 2), "reference": 5.0}
    return out


def decision_seconds(
    ctx: EvaluationContext, config: DecisionConfig, fraction: float = 0.2
) -> float | None:
    """Seconds of one full decision (with sensitivity) alone on the machine.

    The race with the most laps at 20 % distance: about the longest case.
    """
    races = [e for e in dry_races(ctx, config) if e not in SPECIAL_RULES]
    for event_id in sorted(races, key=lambda e: -race_distance(ctx.planner, e)):
        total = race_distance(ctx.planner, event_id)
        rows = ctx.planner.features.filter(pl.col("session_id") == f"{event_id}-R")
        try:
            snapshot = snapshot_from_features(rows, int(total * fraction), total)
        except LookupError:
            continue
        driver = snapshot.cars[len(snapshot.cars) // 2].driver_id
        start = time.perf_counter()
        setup = with_stop_policy(
            planner_setup(ctx.planner, snapshot, {}), ctx.policy.curve(total), driver
        )
        Optimiser(setup, driver, config.optimiser).decide(snapshot.car(driver).compound_rule_met)
        return time.perf_counter() - start
    return None


def run_evaluation(
    engine: Engine,
    data_dir: Path,
    config: DecisionConfig,
    log: Log = print,
    decisions: bool = True,
) -> tuple[dict[str, Any], pl.DataFrame, pl.DataFrame]:
    """Forecasts and decisions of the test seasons: ``(report, forecasts, decisions)``."""
    if config.until is None and set(config.train_seasons) & set(config.test_seasons):
        raise ValueError("training and test seasons overlap")
    ctx = prepare_evaluation(engine, data_dir, config, log, decisions)
    forecasts, skipped = score_forecasts(ctx, config, log)
    by_distance = summarise_forecasts(forecasts)
    scores, summary, seconds = pl.DataFrame(), {}, None
    if decisions:
        seconds = decision_seconds(ctx, config)
        scores, more = score_decisions(ctx, config, log)
        skipped += more
        summary = summarise_decisions(scores)
    report = {
        "label": "HYPOTHETICAL: decision outcomes are simulated in a replay world",
        "train_seasons": list(config.train_seasons),
        "test_seasons": list(config.test_seasons),
        "iterations": config.iterations,
        "seed": config.seed,
        "forecasts": by_distance,
        "decisions": summary,
        "decision_seconds": seconds,
        "wet_races": sorted(ctx.wet),
        "skipped": skipped,
        "targets": check_targets(by_distance, summary, seconds),
    }
    return report, forecasts, scores


__all__ = [
    "DECISION_FRACTIONS",
    "FOCUS_PLACES",
    "FRACTIONS",
    "SPECIAL_RULES",
    "DecisionConfig",
    "EvaluationContext",
    "check_targets",
    "clustered_interval",
    "decision_laps",
    "decision_seconds",
    "dry_races",
    "neutral_schedule",
    "planner_judge",
    "planner_setup",
    "prepare_evaluation",
    "race_distance",
    "replay_setup",
    "run_evaluation",
    "score_decisions",
    "score_forecasts",
    "score_race_decisions",
    "summarise_decisions",
    "summarise_forecasts",
    "usual_plans",
]
