"""Historical reproduction of the simulator (decision S5).

Every component is fitted on the training seasons only; each dry race of the test
seasons is then simulated from what was known before it (grid, practice priors,
season form) and compared with what happened. Two settings:

* ``actual``: the strategies the cars really used (tests the race model);
* ``assumed``: every car on the circuit's most common plan from the training
  seasons (the realistic pre-race forecast).

Baselines: finishing order equal to the grid, and order by the race-pace prior;
each turned into a distribution by the spread of finishing-position changes seen
in the training races, so it can be scored with the same probability metrics.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.models import overtake as passing
from apex.models import practice_data as pdata
from apex.models import race_data as rd
from apex.models.aux_data import load_race_control
from apex.models.aux_registry import AuxConfig, load_aux_data
from apex.models.overtake import OvertakeModel, battle_pairs, tyre_frame
from apex.models.pit_loss import PitLossModel
from apex.models.practice import PacePrior, PracticeModel, TyreReference, WearPrior, wear_table
from apex.models.practice_registry import (
    PracticeConfig,
    _table,
    build_practice_data,
    weekend_inputs,
)
from apex.models.safety_car import SafetyCarModel, deployments
from apex.models.start import StartModel, rps, start_table
from apex.simulation.engine import RaceSetup, SimulationResult, Stint, simulate
from apex.simulation.setup import Calibration, build_setup, calibrate, plan_for

Log = Callable[[str], None]
SETTINGS = ("actual", "assumed")


@dataclass
class SimulationConfig:
    """Settings of a reproduction run.

    Attributes:
        until: Train only on races before this one (``2026-05``), so that the season
            tested may also be a training season. ``None``: whole seasons.
        events: Test only these races of the test seasons.
    """

    train_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    pit_seasons: tuple[int, ...] = (2018, 2019, 2020, 2021, 2022, 2023, 2024)
    iterations: int = 2000
    seed: int = 7
    sc_pit_window: int = 0
    pace_sd_scale: float = 1.0
    until: str | None = None
    events: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Every setting (the race limits only when set, so old hashes stay valid)."""
        out: dict[str, Any] = {
            "train_seasons": list(self.train_seasons),
            "test_seasons": list(self.test_seasons),
            "pit_seasons": list(self.pit_seasons),
            "iterations": self.iterations,
            "seed": self.seed,
            "sc_pit_window": self.sc_pit_window,
            "pace_sd_scale": self.pace_sd_scale,
        }
        if self.until is not None:
            out["until"] = self.until
        if self.events is not None:
            out["events"] = list(self.events)
        return out


@dataclass
class ModelBundle:
    """Component models fitted on the training seasons, plus the calibration."""

    practice: PracticeModel
    pit: PitLossModel
    hazard: SafetyCarModel
    overtake: OvertakeModel
    start: StartModel
    calibration: Calibration
    versions: dict[str, str] = field(default_factory=dict)


@dataclass
class RaceInputs:
    """Training and test data for a reproduction run."""

    grids: pl.DataFrame
    results: pl.DataFrame
    strategies: pl.DataFrame
    lap1: pl.DataFrame
    session_laps: pl.DataFrame
    deployments: pl.DataFrame

    def before(self, event_id: str) -> RaceInputs:
        """Only the races before ``event_id``."""
        earlier = pl.col("event_id") < event_id
        session = pl.col("session_id").str.slice(0, 7) < event_id
        return RaceInputs(
            grids=self.grids.filter(earlier),
            results=self.results.filter(earlier),
            strategies=self.strategies.filter(earlier),
            lap1=self.lap1.filter(earlier),
            session_laps=self.session_laps.filter(session),
            deployments=self.deployments.filter(session),
        )


def load_inputs(engine: Engine, data_dir: Path, config: SimulationConfig) -> RaceInputs:
    """Read grids, results, strategies, lap-1 order and session laps once."""
    seasons = tuple(sorted(set(config.train_seasons) | set(config.test_seasons)))
    lazy = scan_lap_features(data_dir / "processed", seasons)
    lap2 = lazy.filter(pl.col("lap") == 2).collect()
    return RaceInputs(
        grids=rd.load_grids(engine, seasons),
        results=rd.load_results(engine, seasons),
        strategies=rd.load_strategies(engine, seasons),
        lap1=rd.lap_one(lap2),
        deployments=deployments(load_race_control(engine, seasons)),
        session_laps=pdata.load_session_laps(engine, seasons, (*pdata.PRACTICE, "Q", "R")),
    )


def fit_bundle(
    engine: Engine, data_dir: Path, inputs: RaceInputs, config: SimulationConfig, log: Log = print
) -> ModelBundle:
    """Fit every component on the training seasons only (and before ``config.until``)."""
    train = list(config.train_seasons)
    if config.until is not None:
        inputs = inputs.before(config.until)
    log("fitting the practice priors")
    laps = inputs.session_laps.filter(pl.col("season").is_in(train))
    practice_data = build_practice_data(laps, PracticeConfig(seasons=tuple(train)))
    events = sorted(practice_data.targets["event_id"].unique().to_list())
    pace = PacePrior("quali")
    pace.fit(_table(practice_data, events))
    reference = TyreReference.from_tyres(practice_data.tyres)
    wear = WearPrior("blend")
    wear.fit(
        practice_data.tyres, wear_table(practice_data.tyres, practice_data.runs, reference.fuel)
    )
    practice = PracticeModel(pace, wear, reference)

    log("fitting pit loss, safety car and overtaking")
    aux = load_aux_data(
        engine,
        data_dir,
        AuxConfig(
            pit_seasons=config.pit_seasons, seasons=tuple(train), selection_seasons=tuple(train)
        ),
    )
    if config.until is not None:
        aux = aux.before(config.until)
    pit = PitLossModel(kind="circuit", recency=1.0)
    pit.fit(aux.stops)
    hazard = SafetyCarModel(kind="logistic")
    hazard.fit(aux.hazard)
    overtake = OvertakeModel(kind="logistic", close=True, freshness=passing.FRESHNESS)
    overtake.fit(battle_pairs(tyre_frame(aux.pace_laps, aux.pace_laps), aux.features))

    log("fitting the start model and the calibration")
    train_events = (
        inputs.results.filter(pl.col("season").is_in(train))["event_id"].unique().to_list()
    )
    start = StartModel("latent")
    table = start_table(
        inputs.grids.filter(pl.col("event_id").is_in(train_events)),
        inputs.lap1.filter(pl.col("event_id").is_in(train_events)),
        practice_data.form,
    )
    start.fit(table)
    calibration = calibration_for(inputs, practice_data.race_laps, aux.hazard, train)
    return ModelBundle(practice, pit, hazard, overtake, start, calibration)


def calibration_for(
    inputs: RaceInputs, race_laps: pl.DataFrame, hazard: pl.DataFrame, seasons: Sequence[int]
) -> Calibration:
    """:func:`calibrate` on the races of ``seasons``.

    Args:
        inputs: Grids, results, strategies, lap-1 order and session laps.
        race_laps: Clean race laps of those seasons (``PracticeData.race_laps``).
        hazard: Safety-car hazard rows of those seasons.
        seasons: Seasons to calibrate on.
    """
    events = inputs.results.filter(pl.col("season").is_in(list(seasons)))["event_id"].unique()
    in_events = pl.col("event_id").is_in(events.to_list())
    race = inputs.session_laps.filter(
        pl.col("season").is_in(list(seasons)) & (pl.col("session_type") == "R")
    )
    return calibrate(
        race_laps,
        race,
        inputs.grids.filter(in_events),
        inputs.lap1.filter(in_events),
        rd.neutral_periods(hazard),
        inputs.results.filter(pl.col("season").is_in(list(seasons))),
        inputs.strategies.filter(in_events),
    )


def actual_plans(strategies: pl.DataFrame, event_id: str) -> dict[str, tuple[Stint, ...]]:
    """The cars' real strategies in a race (unknown compounds as the previous one)."""
    plans: dict[str, tuple[Stint, ...]] = {}
    for (driver,), plan in (
        strategies.filter(pl.col("event_id") == event_id)
        .sort("stop")
        .group_by("driver_id", maintain_order=True)
    ):
        out: list[Stint] = []
        for lap, compound in plan.select("lap", "compound").iter_rows():
            c = compound if compound in pdata.DRY else (out[-1].compound if out else "medium")
            if out and lap <= out[-1].lap:
                continue
            out.append(Stint(int(lap), str(c)))
        if out:
            plans[str(driver)] = tuple(out)
    return plans


def race_setup(
    engine: Engine,
    bundle: ModelBundle,
    inputs: RaceInputs,
    event_id: str,
    setting: str,
    sc_pit_window: int = 0,
    pace_sd_scale: float = 1.0,
) -> RaceSetup:
    """The setup of one race from what was known before it."""
    weekend = weekend_inputs(engine, event_id, bundle.practice)
    priors = bundle.practice.weekend_priors(
        weekend.event_id, weekend.circuit_id, weekend.drivers, weekend.practice_wear
    )
    grid_rows = inputs.grids.filter(pl.col("event_id") == event_id)
    grid = dict(grid_rows.select("driver_id", "grid").iter_rows())
    if not grid:
        raise LookupError(f"no starting grid for {event_id}")
    pole = float(grid_rows["pole_s"][0])
    # The distance run by the winner: the scheduled distance unless the race was
    # shortened (decision S5); circuit history when the result is missing.
    distance = inputs.results.filter(pl.col("event_id") == event_id)["race_laps"].to_numpy()
    known = distance[~np.isnan(distance.astype(float))] if distance.size else distance
    laps = (
        int(known.max())
        if known.size
        else bundle.calibration.race_laps.get(weekend.circuit_id, 57)
    )
    if setting == "actual":
        plans = actual_plans(inputs.strategies, event_id)
    else:
        fractions = bundle.calibration.strategies.get(
            weekend.circuit_id, bundle.calibration.default_strategy
        )
        plan = plan_for(fractions, laps)
        plans = dict.fromkeys(grid, plan)
    forms = {d.driver_id: d.inputs.form for d in priors.drivers}
    ordered = sorted(grid, key=lambda d: (forms.get(d) is None, forms.get(d) or 0.0))
    form_rank = {d: float(i + 1) for i, d in enumerate(ordered)}
    setup = build_setup(
        priors,
        grid,
        form_rank,
        plans,
        laps,
        pole,
        bundle.calibration,
        bundle.pit,
        bundle.hazard,
        bundle.overtake.pass_curve(weekend.circuit_id),
        bundle.start,
        bundle.practice.wear.fuel,
    )
    cars = tuple(replace(c, pace_sd_pct=c.pace_sd_pct * pace_sd_scale) for c in setup.cars)
    # Known strategies are fixed; assumed ones carry the spread of real stop laps.
    stop_sd = 0.0 if setting == "actual" else bundle.calibration.stop_sd_fraction * laps
    return replace(setup, sc_pit_window=sc_pit_window, cars=cars, stop_sd_laps=stop_sd)


def _baseline_samples(
    order: np.ndarray, spread: np.ndarray, rng: np.random.Generator, draws: int
) -> np.ndarray:
    """Positions from a base order plus finishing-position noise, ranked."""
    score = order[None, :] + spread[None, :] * rng.standard_normal((draws, order.size))
    return np.argsort(np.argsort(score, axis=1), axis=1) + 1


def position_spread(results: pl.DataFrame, grids: pl.DataFrame) -> np.ndarray:
    """Standard deviation of (finish - grid) per grid slot in training races (1..20)."""
    joined = results.join(grids, on=["event_id", "driver_id"]).with_columns(
        finish=pl.coalesce("position", pl.lit(21))
    )
    spread = np.full(26, float(np.std((joined["finish"] - joined["grid"]).to_numpy())))
    for g, part in joined.group_by("grid"):
        values = (part["finish"] - part["grid"]).to_numpy()
        if values.size >= 10:
            spread[int(g[0])] = float(np.std(values))
    return spread


def randomised_pit(
    samples: np.ndarray, actual: np.ndarray, rng: np.random.Generator
) -> np.ndarray:
    """Randomised probability integral transform of discrete positions.

    ``u = F(a - 1) + V * (F(a) - F(a - 1))`` with ``V`` uniform: uniform on [0, 1]
    when the forecast is calibrated, unlike inclusive quantile intervals, which
    over-cover integer outcomes by construction.
    """
    below = (samples < actual[None, :]).mean(axis=0)
    at_or_below = (samples <= actual[None, :]).mean(axis=0)
    return np.asarray(below + rng.random(actual.size) * (at_or_below - below), dtype=np.float64)


def race_metrics(
    samples: np.ndarray, actual: np.ndarray, rng: np.random.Generator | None = None
) -> dict[str, Any]:
    """Probability and point metrics of position samples against the result.

    Coverage is that of central intervals of the randomised PIT
    (:func:`randomised_pit`).
    """
    median = np.median(samples, axis=0)
    u = randomised_pit(samples, actual, rng or np.random.default_rng(0))
    out: dict[str, Any] = {
        "rps": rps(samples, actual),
        "abs": np.abs(median - actual),
        "in50": (u >= 0.25) & (u <= 0.75),
        "in80": (u >= 0.1) & (u <= 0.9),
        "pit": u,
        "rank": float(
            pl.DataFrame({"a": actual, "m": median})
            .select(pl.corr("a", "m", method="spearman"))
            .item()
        ),
    }
    for name, k in (("win", 1), ("podium", 3), ("top10", 10)):
        p = (samples <= k).mean(axis=0)
        out[f"brier_{name}"] = (p - (actual <= k)) ** 2
    return out


def _summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = ("abs", "in50", "in80", "pit", "brier_win", "brier_podium", "brier_top10")
    concat = {k: np.concatenate([r[k] for r in rows]) for k in keys}
    pit_hist = np.histogram(concat["pit"], bins=5, range=(0.0, 1.0))[0] / concat["pit"].size
    return {
        "races": len(rows),
        "cars": int(concat["abs"].size),
        "rps": round(float(np.mean([r["rps"] for r in rows])), 5),
        "mae": round(float(np.mean(concat["abs"])), 4),
        "rank_corr": round(float(np.nanmean([r["rank"] for r in rows])), 4),
        "coverage_0.5": round(float(np.mean(concat["in50"])), 4),
        "coverage_0.8": round(float(np.mean(concat["in80"])), 4),
        "brier_win": round(float(np.mean(concat["brier_win"])), 5),
        "brier_podium": round(float(np.mean(concat["brier_podium"])), 5),
        "brier_top10": round(float(np.mean(concat["brier_top10"])), 5),
        "pit_quintiles": [round(float(x), 4) for x in pit_hist],
    }


def actual_positions(results: pl.DataFrame, event_id: str, drivers: Sequence[str]) -> np.ndarray:
    """Finishing positions; unclassified cars ranked after the classified by laps."""
    race = results.filter(pl.col("event_id") == event_id)
    key = race.with_columns(
        k=pl.when(pl.col("position").is_not_null())
        .then(pl.col("position"))
        .otherwise(1000 - pl.col("laps").fill_null(0))
    )
    ranked = dict(key.sort("k").with_row_index("r", 1).select("driver_id", "r").iter_rows())
    present = [ranked.get(d, 10_000) for d in drivers]
    order = np.argsort(np.argsort(np.array(present)))
    return np.asarray(order + 1, dtype=np.int64)


def evaluate_reproduction(
    engine: Engine,
    data_dir: Path,
    config: SimulationConfig,
    log: Log = print,
    inputs: RaceInputs | None = None,
    bundle: ModelBundle | None = None,
    settings: Sequence[str] = SETTINGS,
) -> dict[str, Any]:
    """Simulate every dry test race in ``settings`` and score against the results."""
    inputs = inputs or load_inputs(engine, data_dir, config)
    bundle = bundle or fit_bundle(engine, data_dir, inputs, config, log)
    test_laps = inputs.session_laps.filter(pl.col("season").is_in(list(config.test_seasons)))
    wet = set(pdata.wet_sessions(test_laps))
    events = sorted(
        e
        for e in inputs.results.filter(pl.col("season").is_in(list(config.test_seasons)))[
            "event_id"
        ]
        .unique()
        .to_list()
        if f"{e}-R" not in wet and (config.events is None or e in config.events)
    )
    known = inputs if config.until is None else inputs.before(config.until)
    train_events = (
        known.results.filter(pl.col("season").is_in(list(config.train_seasons)))["event_id"]
        .unique()
        .to_list()
    )
    spread = position_spread(
        inputs.results.filter(pl.col("event_id").is_in(train_events)),
        inputs.grids.filter(pl.col("event_id").is_in(train_events)),
    )
    rng = np.random.default_rng(config.seed)
    scored: dict[str, list[dict[str, Any]]] = {s: [] for s in (*settings, "grid", "prior")}
    sc_rows, time_rows, races = [], [], []
    skipped: dict[str, str] = {}
    seconds = 0.0
    for event_id in events:
        try:
            setups = {
                s: race_setup(
                    engine, bundle, inputs, event_id, s, config.sc_pit_window, config.pace_sd_scale
                )
                for s in settings
            }
        except LookupError as exc:
            skipped[event_id] = str(exc)
            continue
        drivers = [c.driver_id for c in setups["actual"].cars]
        actual = actual_positions(inputs.results, event_id, drivers)
        for setting, setup in setups.items():
            if setting == "assumed":
                setup = _same_cars(setup, drivers)
            started = time.perf_counter()
            result = simulate(setup, config.iterations, config.seed)
            seconds += time.perf_counter() - started
            scored[setting].append(race_metrics(result.position, actual, rng))
            if setting == "actual":
                sc_rows.append(_sc_row(event_id, result, inputs))
                time_rows.append(_time_row(event_id, result, inputs))
        cars = setups["actual"].cars
        grid_order = np.array([c.grid for c in cars], dtype=float)
        prior_order = np.argsort(np.argsort([c.pace_pct for c in cars])) + 1.0
        car_spread = spread[np.clip(grid_order.astype(int), 0, spread.size - 1)]
        grid_samples = _baseline_samples(grid_order, car_spread, rng, config.iterations)
        prior_samples = _baseline_samples(prior_order, car_spread, rng, config.iterations)
        scored["grid"].append(race_metrics(grid_samples, actual, rng))
        scored["prior"].append(race_metrics(prior_samples, actual, rng))
        races.append(event_id)
        log(f"simulated {event_id}")
    sc = pl.DataFrame(sc_rows)
    report = {
        "races": races,
        "skipped": skipped,
        "settings": {k: _summarise(v) for k, v in scored.items() if v},
        "safety_car": _sc_summary(sc, bundle.calibration.any_neutral_rate) if sc.height else {},
        "race_time": _time_summary(pl.DataFrame(time_rows)) if time_rows else {},
        "calibration": bundle.calibration.to_dict(),
        "start": bundle.start.to_dict(),
        "seconds_simulating": round(seconds, 2),
        "config": config.to_dict(),
    }
    return report


SPREAD_SCALES = (0.25, 0.5, 0.75, 1.0)


def select_spread(
    engine: Engine,
    data_dir: Path,
    inputs: RaceInputs,
    config: SimulationConfig,
    log: Log = print,
) -> dict[str, Any]:
    """Choose the car-pace spread factor across the training seasons (decision S6).

    Each training season is reproduced with known strategies for every factor in
    :data:`SPREAD_SCALES`, with components fitted on the other training seasons.
    The factor with the lowest ranked probability score averaged over the seasons is
    chosen. The test seasons are not used.
    """
    if len(config.train_seasons) < 2:
        return {"chosen": 1.0, "scores": {}}
    seasons: dict[str, dict[str, Any]] = {str(scale): {} for scale in SPREAD_SCALES}
    for held_out in config.train_seasons:
        inner = replace(
            config,
            train_seasons=tuple(s for s in config.train_seasons if s != held_out),
            test_seasons=(held_out,),
            pit_seasons=tuple(s for s in config.pit_seasons if s != held_out),
            iterations=min(config.iterations, 500),
        )
        bundle = fit_bundle(engine, data_dir, inputs, inner, log)
        for scale in SPREAD_SCALES:
            report = evaluate_reproduction(
                engine,
                data_dir,
                replace(inner, pace_sd_scale=scale),
                log=lambda _: None,
                inputs=inputs,
                bundle=bundle,
                settings=("actual",),
            )
            row = report["settings"]["actual"]
            seasons[str(scale)][str(held_out)] = row
            log(
                f"spread {scale} on {held_out}: RPS {row['rps']}, coverage"
                f" {row['coverage_0.5']} / {row['coverage_0.8']}"
            )
    return choose_spread(seasons)


def choose_spread(seasons: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The factor with the lowest mean RPS over the held-out seasons."""
    scores = {
        scale: {
            key: round(float(np.mean([row[key] for row in rows.values()])), 5)
            for key in ("rps", "mae", "coverage_0.5", "coverage_0.8")
        }
        for scale, rows in seasons.items()
    }
    chosen = min(scores, key=lambda k: scores[k]["rps"])
    return {"chosen": float(chosen), "scores": scores, "seasons": seasons}


def _same_cars(setup: RaceSetup, drivers: Sequence[str]) -> RaceSetup:
    keep = tuple(c for c in setup.cars if c.driver_id in set(drivers))
    return replace(setup, cars=keep)


def _sc_row(event_id: str, result: SimulationResult, inputs: RaceInputs) -> dict[str, Any]:
    real = inputs.deployments.filter(pl.col("session_id") == f"{event_id}-R")
    return {
        "event_id": event_id,
        "actual_sc": int((real["kind"] == "SC").sum()),
        "actual_vsc": int((real["kind"] == "VSC").sum()),
        "p_sc": float(np.mean(result.sc_count > 0)),
        "p_any": float(np.mean((result.sc_count + result.vsc_count) > 0)),
        "mean_sc": float(np.mean(result.sc_count)),
        "mean_vsc": float(np.mean(result.vsc_count)),
    }


def _sc_summary(sc: pl.DataFrame, rate: float) -> dict[str, Any]:
    def mean(column: str) -> float:
        return round(float(np.mean(sc[column].to_numpy())), 4)

    any_real = ((sc["actual_sc"] + sc["actual_vsc"]) > 0).to_numpy().astype(float)
    p_any = sc["p_any"].to_numpy()
    return {
        "observed_any": round(float(np.mean(any_real)), 4),
        "observed_sc_per_race": round(float(np.mean(sc["actual_sc"].to_numpy())), 4),
        "observed_vsc_per_race": round(float(np.mean(sc["actual_vsc"].to_numpy())), 4),
        "brier_any": round(float(np.mean((p_any - any_real) ** 2)), 4),
        "brier_any_training_rate": round(float(np.mean((rate - any_real) ** 2)), 4),
        "training_rate_any": round(rate, 4),
        "mean_p_any": mean("p_any"),
        "mean_p_sc": mean("p_sc"),
        "mean_sc_per_race": mean("mean_sc"),
        "mean_vsc_per_race": mean("mean_vsc"),
        "per_race": sc.to_dicts(),
    }


def _time_row(event_id: str, result: SimulationResult, inputs: RaceInputs) -> dict[str, Any]:
    winner = np.min(result.finish_time_s, axis=1)
    actual = inputs.results.filter((pl.col("event_id") == event_id) & (pl.col("position") == 1))
    real = actual["duration_s"][0] if actual.height else None
    median = float(np.median(winner))
    return {
        "event_id": event_id,
        "winner_time_median_s": round(median, 1),
        "winner_time_actual_s": None if real is None else round(float(real), 1),
        "error_s": None if real is None else round(median - float(real), 1),
    }


def _time_summary(times: pl.DataFrame) -> dict[str, Any]:
    errors = times["error_s"].drop_nulls().to_numpy()
    return {
        "races": int(errors.size),
        "median_abs_error_s": round(float(np.median(np.abs(errors))), 1) if errors.size else None,
        "median_error_s": round(float(np.median(errors)), 1) if errors.size else None,
        "per_race": times.to_dicts(),
    }


def run_reproduction(
    engine: Engine, data_dir: Path, config: SimulationConfig, log: Log = print
) -> dict[str, Any]:
    """Choose the spread on the training seasons, then reproduce the test seasons."""
    inputs = load_inputs(engine, data_dir, config)
    log("choosing the car-pace spread across the training seasons")
    spread = select_spread(engine, data_dir, inputs, config, log)
    chosen = replace(config, pace_sd_scale=float(spread["chosen"]))
    log(f"fitting on {list(config.train_seasons)} and reproducing {list(config.test_seasons)}")
    bundle = fit_bundle(engine, data_dir, inputs, chosen, log)
    report = evaluate_reproduction(engine, data_dir, chosen, log, inputs=inputs, bundle=bundle)
    report["spread_selection"] = spread
    if report["races"]:
        setup = race_setup(engine, bundle, inputs, report["races"][0], "actual")
        report["benchmark"] = benchmark(setup, 2000, config.seed)
    return report


def benchmark(setup: RaceSetup, iterations: int = 2000, seed: int = 7) -> dict[str, float]:
    """Wall time of one simulation (best of three)."""
    best = float("inf")
    for _ in range(3):
        started = time.perf_counter()
        simulate(setup, iterations, seed)
        best = min(best, time.perf_counter() - started)
    return {
        "iterations": iterations,
        "cars": len(setup.cars),
        "laps": setup.laps,
        "seconds": round(best, 3),
    }


__all__ = [
    "SETTINGS",
    "ModelBundle",
    "RaceInputs",
    "SimulationConfig",
    "actual_plans",
    "actual_positions",
    "benchmark",
    "calibration_for",
    "choose_spread",
    "evaluate_reproduction",
    "fit_bundle",
    "load_inputs",
    "position_spread",
    "race_metrics",
    "race_setup",
    "run_reproduction",
    "select_spread",
]
