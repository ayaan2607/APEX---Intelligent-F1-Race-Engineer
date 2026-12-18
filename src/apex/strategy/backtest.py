"""Backtest of the undercut evaluator on real undercut attempts (decision W6).

Every model is fitted on the training seasons only: the simulator's components
(:func:`apex.simulation.evaluation.fit_bundle`), the tyre curve and pace window
(:meth:`apex.models.race_pace.RacePace.fit`) and the rival-response model. Each
test attempt (green, labelled; see :mod:`apex.models.undercut_data`) is then
predicted from the race as it stood at the end of the lap before the stop.

Settings:

* ``known``: every car's real later stops, including the defender's (an oracle
  for the defender's response; isolates the race model).
* ``predicted``: the circuit's usual plan for every car and the defender's
  response from the response model (what the evaluator knows live), raw and
  corrected by the window calibration. The calibration is fitted on the training
  seasons' attempts, each scored with models of the other training seasons
  (:func:`cross_season_scores`). With ``forecast_plans`` the next stops come from the
  stop forecast instead; this did not pass its 2025 test and is off (decision C6).

Baselines, fitted on the training attempts: the historical success rate and a
logistic regression on the gap alone.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.models import aux_data
from apex.models.pace_registry import load_pace_laps
from apex.models.pit_loss import lane_spread
from apex.models.race_pace import RacePace
from apex.models.response import ResponseModel, binary_report, response_rows
from apex.models.response_registry import load_attempts
from apex.models.safety_car import logistic_fit
from apex.models.stop_forecast import NeutralRates, StopForecaster
from apex.models.stop_policy import StopPolicy
from apex.models.stop_registry import load_stop_rows
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.models.window_calibration import WindowCalibration
from apex.simulation.engine import Stint
from apex.simulation.evaluation import (
    ModelBundle,
    RaceInputs,
    SimulationConfig,
    fit_bundle,
    load_inputs,
)
from apex.simulation.setup import plan_for
from apex.simulation.snapshot import (
    RaceSnapshot,
    future_stops,
    mid_race_setup,
    remaining_plan,
    snapshot_from_features,
)
from apex.strategy.forecast_plans import forecast_plans
from apex.strategy.pit_window import PitWindowEvaluator, WindowConfig

Log = Callable[[str], None]


@dataclass(frozen=True)
class BacktestConfig:
    """Seasons and simulation settings of the backtest.

    Attributes:
        until: Train only on races before this one; ``None``: whole seasons.
        events: Score only attempts of these races.
    """

    train_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    iterations: int = 500
    seed: int = 7
    limit: int | None = None
    forecast_plans: bool = False
    until: str | None = None
    events: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Every setting (the race limits only when set)."""
        out: dict[str, Any] = {
            "train_seasons": list(self.train_seasons),
            "test_seasons": list(self.test_seasons),
            "iterations": self.iterations,
            "seed": self.seed,
            "limit": self.limit,
            "forecast_plans": self.forecast_plans,
        }
        if self.until is not None:
            out["until"] = self.until
        if self.events is not None:
            out["events"] = list(self.events)
        return out


@dataclass
class BacktestContext:
    """Everything fitted on the training seasons, plus the test-race data."""

    bundle: ModelBundle
    inputs: RaceInputs
    pace: RacePace
    response: ResponseModel
    attempts: pl.DataFrame
    features: pl.DataFrame
    pace_laps: pl.DataFrame
    baseline_rate: float
    gap_coef: list[float] = field(default_factory=list)
    stop_spread: tuple[float, float] | None = None
    calibration: WindowCalibration | None = None
    forecaster: StopForecaster | None = None
    """Set when next stops are forecast instead of taken from the usual plan."""

    def gap_logistic(self, gap: np.ndarray) -> np.ndarray:
        """The gap-only baseline."""
        z = self.gap_coef[0] + self.gap_coef[1] * gap
        return np.asarray(1.0 / (1.0 + np.exp(-z)), dtype=np.float64)


def labelled(attempts: pl.DataFrame) -> pl.DataFrame:
    """Green attempts with a defined outcome."""
    return attempts.filter(pl.col("green") & pl.col("success").is_not_null())


def _pit_seasons(config: BacktestConfig) -> tuple[int, ...]:
    """Pit losses also use the years without tyre data.

    A tested season is left out, unless ``until`` keeps its later races away.
    """
    seasons = sorted(set(SimulationConfig.pit_seasons) | set(config.train_seasons))
    return tuple(s for s in seasons if config.until is not None or s not in config.test_seasons)


def prepare(
    engine: Engine, data_dir: Path, config: BacktestConfig, log: Log = print
) -> BacktestContext:
    """Fit every component on the training seasons and load the test races."""
    seasons = tuple(sorted(set(config.train_seasons) | set(config.test_seasons)))
    sim_config = SimulationConfig(
        train_seasons=config.train_seasons,
        test_seasons=config.test_seasons,
        pit_seasons=_pit_seasons(config),
        until=config.until,
    )
    earlier = (
        pl.lit(True)
        if config.until is None
        else pl.col("session_id").str.slice(0, 7) < config.until
    )
    inputs = load_inputs(engine, data_dir, sim_config)
    bundle = fit_bundle(engine, data_dir, inputs, sim_config, log=log)
    log("fitting the tyre curve and pace window")
    train_laps, _ = load_pace_laps(data_dir / "processed", config.train_seasons)
    pace = RacePace.fit(train_laps.filter(earlier))
    log("building undercut attempts and fitting the response model and baselines")
    attempts = load_attempts(data_dir, seasons)
    train = attempts.filter(pl.col("season").is_in(list(config.train_seasons)) & earlier)
    response = ResponseModel().fit(response_rows(train))
    outcomes = labelled(train)
    y = outcomes["success"].to_numpy().astype(float)
    gap = outcomes["gap_s"].to_numpy().astype(float)
    coef = logistic_fit(np.column_stack([np.ones(gap.size), gap]), y, np.zeros(gap.size), 1e-3)
    features = (
        scan_lap_features(data_dir / "processed", config.test_seasons)
        .filter(pl.col("session_type") == "R")
        .collect()
    )
    pace_laps, _ = load_pace_laps(data_dir / "processed", config.test_seasons)
    spread = lane_spread(aux_data.load_pit_stops(engine, config.train_seasons).filter(earlier))
    forecaster = None
    if config.forecast_plans:
        stops = load_stop_rows(data_dir, config.train_seasons).filter(earlier)
        forecaster = StopForecaster(StopPolicy().fit(stops), NeutralRates.fit(stops))
    return BacktestContext(
        bundle=bundle,
        inputs=inputs,
        pace=pace,
        response=response,
        attempts=attempts,
        features=features,
        pace_laps=pace_laps,
        baseline_rate=float(y.mean()),
        gap_coef=coef.tolist(),
        stop_spread=spread,
        forecaster=forecaster,
    )


def _evaluator(
    ctx: BacktestContext,
    snapshot: RaceSnapshot,
    plans: dict[str, Any],
    window: WindowConfig,
    response: ResponseModel | None,
) -> PitWindowEvaluator:
    session = snapshot.session_id
    laps = ctx.pace_laps.filter(
        (pl.col("session_id") == session) & (pl.col("lap") <= snapshot.lap)
    )
    bundle = ctx.bundle
    setup = mid_race_setup(
        snapshot,
        ctx.pace,
        ctx.pace.current(laps),
        plans,
        bundle.calibration,
        bundle.pit,
        bundle.hazard,
        bundle.overtake.pass_curve(snapshot.circuit_id),
        bundle.start,
        stop_spread=ctx.stop_spread,
    )
    return PitWindowEvaluator(
        setup, response, window, ctx.calibration if response is not None else None
    )


def _assumed_plans(
    ctx: BacktestContext, snapshot: RaceSnapshot, rows: pl.DataFrame
) -> dict[str, tuple[Stint, ...]]:
    """Every car's coming stops as assumed live."""
    if ctx.forecaster is not None:
        return forecast_plans(snapshot, rows, ctx.forecaster)
    calibration, total = ctx.bundle.calibration, snapshot.total_laps
    fractions = calibration.strategies.get(snapshot.circuit_id, calibration.default_strategy)
    plan = plan_for(fractions, total)
    return {c.driver_id: remaining_plan(c, plan, snapshot.lap, total) for c in snapshot.cars}


def score_attempt(
    ctx: BacktestContext, attempt: dict[str, Any], window: WindowConfig
) -> dict[str, Any]:
    """Both settings' predictions for one attempt."""
    session, lap = attempt["session_id"], int(attempt["lap"])
    event, total = attempt["event_id"], int(attempt["total_laps"])
    attacker, defender = attempt["attacker"], attempt["defender"]
    rows = ctx.features.filter(pl.col("session_id") == session)
    snapshot = snapshot_from_features(rows, lap - 1, total)
    new = attempt["attacker_new_compound"]
    compound = new if new in DRY_COMPOUNDS else None

    known_plans = {
        c.driver_id: future_stops(ctx.inputs.strategies, event, c, lap - 1, total)
        for c in snapshot.cars
    }
    known = _evaluator(ctx, snapshot, known_plans, window, None)
    stop = int(attempt["defender_stop_lap"])
    outcome = known.scenario(
        attacker, defender, known.plan(attacker), known.plan(defender), stop + 1
    )

    assumed = _assumed_plans(ctx, snapshot, rows)
    predicted = _evaluator(ctx, snapshot, assumed, window, ctx.response)
    option = predicted.undercut_option(attacker, defender, lap, compound)
    return {
        "session_id": session,
        "season": int(event[:4]),
        "lap": lap,
        "attacker": attacker,
        "defender": defender,
        "gap_s": attempt["gap_s"],
        "success": bool(attempt["success"]),
        "response": bool(attempt["response"]),
        "gap_change_s": attempt["gap_change_s"],
        "p_known": outcome.p_ahead,
        "gain_known_s": outcome.gain_s,
        "p_predicted": option.p_gain_raw,
        "p_calibrated": option.p_gain,
        "p_cover": option.p_cover,
        "p_stay": option.p_stay,
        "q_response": option.response_probability,
        "gain_predicted_s": option.expected_gain_s,
        "traffic_risk": option.traffic_risk,
    }


def _confident(y: np.ndarray, p: np.ndarray, cut: float = 0.5) -> dict[str, Any]:
    mask = p >= cut
    if not mask.any():
        return {"n": 0}
    return {
        "n": int(mask.sum()),
        "mean_prediction": round(float(p[mask].mean()), 4),
        "observed": round(float(y[mask].mean()), 4),
    }


def _gap_error(actual: np.ndarray, predicted: np.ndarray) -> dict[str, Any]:
    ok = np.isfinite(actual) & np.isfinite(predicted)
    if not ok.any():
        return {"n": 0}
    error = predicted[ok] - actual[ok]
    return {
        "n": int(ok.sum()),
        "mae_s": round(float(np.mean(np.abs(error))), 3),
        "bias_s": round(float(np.mean(error)), 3),
        "rmse_s": round(float(np.sqrt(np.mean(error**2))), 3),
    }


def summarise_backtest(scored: pl.DataFrame, ctx: BacktestContext) -> dict[str, Any]:
    """Probability metrics of both settings and both baselines on the same attempts."""
    y = scored["success"].to_numpy().astype(float)
    gap = scored["gap_s"].to_numpy().astype(float)
    predictions = {
        "evaluator_known": scored["p_known"].to_numpy().astype(float),
        "evaluator_predicted": scored["p_predicted"].to_numpy().astype(float),
        "evaluator_calibrated": scored["p_calibrated"].to_numpy().astype(float),
        "rate": np.full(y.size, ctx.baseline_rate),
        "gap_logistic": ctx.gap_logistic(gap),
        # Diagnostic: assumed plans, but the defender's real response.
        "predicted_response_known": np.where(
            scored["response"].to_numpy(),
            scored["p_cover"].fill_null(scored["p_stay"]).to_numpy().astype(float),
            scored["p_stay"].to_numpy().astype(float),
        ),
    }
    report: dict[str, Any] = {
        name: {**binary_report(y, p), "confident": _confident(y, p)}
        for name, p in predictions.items()
    }
    actual = scored["gap_change_s"].cast(pl.Float64).fill_null(np.nan).to_numpy()
    report["gap_change"] = {
        "known": _gap_error(actual, scored["gain_known_s"].to_numpy().astype(float)),
        "predicted": _gap_error(actual, scored["gain_predicted_s"].to_numpy().astype(float)),
    }
    q = scored["q_response"].to_numpy().astype(float)
    report["response"] = binary_report(scored["response"].to_numpy().astype(float), q)
    report["attempts"] = scored.height
    report["success_rate"] = round(float(y.mean()), 4)
    return report


TARGETS = {
    "beats_rate": "Brier and log loss below the historical rate (both settings)",
    "near_gap_logistic": "Brier at most 0.005 above the gap-only logistic (both settings)",
    "ece": "calibration error at most 0.05 (known), or 0.02 above its noise floor (calibrated)",
    "confident": "where P >= 0.5: realised rate within 10 points of the mean P (both settings)",
    "speed": "one undercut window (8 laps x 2 responses x 500 iterations) under 2 s",
}


def check_targets(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each target: met or not, with the numbers.

    The two settings are the known stops (Milestone 13) and the predicted response
    after the window calibration (decision W8).
    """
    rate, gap = report["rate"], report["gap_logistic"]
    out: dict[str, dict[str, Any]] = {}
    for setting in ("evaluator_known", "evaluator_calibrated"):
        row = report[setting]
        conf = row["confident"]
        out[f"beats_rate/{setting}"] = {
            "met": row["brier"] < rate["brier"] and row["log_loss"] < rate["log_loss"],
            "value": [row["brier"], row["log_loss"]],
            "reference": [rate["brier"], rate["log_loss"]],
        }
        out[f"ece/{setting}"] = {
            "met": row["ece"]
            <= (0.05 if setting == "evaluator_known" else row["ece_floor"] + 0.02),
            "value": row["ece"],
            "noise_floor": row["ece_floor"],
        }
        out[f"confident/{setting}"] = {
            "met": conf["n"] > 0 and abs(conf["observed"] - conf["mean_prediction"]) <= 0.10,
            "value": conf,
        }
        out[f"near_gap_logistic/{setting}"] = {
            "met": row["brier"] <= gap["brier"] + 0.005,
            "value": row["brier"],
            "reference": gap["brier"],
        }
    seconds = report.get("benchmark", {}).get("seconds")
    out["speed"] = {"met": seconds is not None and seconds < 2.0, "value": seconds}
    return out


def score_attempts(
    ctx: BacktestContext, config: BacktestConfig, log: Log = print
) -> tuple[pl.DataFrame, pl.DataFrame, list[str]]:
    """Score the test seasons' attempts: (attempts, scores, skipped)."""
    test = labelled(ctx.attempts.filter(pl.col("season").is_in(list(config.test_seasons))))
    test = test.filter(pl.col("lap") >= 3)
    if config.events is not None:
        races = pl.col("session_id").str.slice(0, 7)
        test = test.filter(races.is_in(list(config.events)))
    if config.limit is not None:
        test = test.head(config.limit)
    window = WindowConfig(iterations=config.iterations, seed=config.seed)
    rows, skipped = [], []
    log(f"scoring {test.height} attempts of {list(config.test_seasons)}")
    for attempt in test.iter_rows(named=True):
        try:
            rows.append(score_attempt(ctx, attempt, window))
        except (LookupError, ValueError) as error:
            skipped.append(f"{attempt['session_id']} lap {attempt['lap']}: {error}")
    return test, pl.DataFrame(rows, infer_schema_length=None), skipped


def cross_season_scores(
    engine: Engine,
    data_dir: Path,
    seasons: Sequence[int],
    iterations: int = BacktestConfig.iterations,
    seed: int = BacktestConfig.seed,
    log: Log = print,
    forecast_plans: bool = False,
) -> pl.DataFrame:
    """Every season's attempts, each scored with models fitted on the other seasons.

    No model sees the season it predicts. An earlier season may be predicted from a
    later one: fine for choosing a correction inside the training seasons, not a
    forward test.
    """
    if len(set(seasons)) < 2:
        raise ValueError("cross-season scoring needs at least two seasons")
    parts = []
    for season in sorted(set(seasons)):
        config = BacktestConfig(
            train_seasons=tuple(s for s in sorted(set(seasons)) if s != season),
            test_seasons=(season,),
            iterations=iterations,
            seed=seed,
            forecast_plans=forecast_plans,
        )
        log(f"calibration data: {season} with models of {list(config.train_seasons)}")
        ctx = prepare(engine, data_dir, config, lambda _: None)
        _, scored, skipped = score_attempts(ctx, config, log)
        if skipped:
            log(f"skipped {len(skipped)}: {skipped[:3]}")
        parts.append(scored)
    return pl.concat(parts, how="vertical_relaxed")


def run_backtest(
    engine: Engine, data_dir: Path, config: BacktestConfig, log: Log = print
) -> tuple[dict[str, Any], pl.DataFrame]:
    """Fit on the training seasons, score every test attempt, summarise."""
    ctx = prepare(engine, data_dir, config, log)
    if len(config.train_seasons) > 1:
        ctx.calibration = WindowCalibration().fit(
            cross_season_scores(
                engine,
                data_dir,
                config.train_seasons,
                config.iterations,
                config.seed,
                log,
                config.forecast_plans,
            )
        )
    else:
        log("one training season: undercut probabilities stay uncorrected")
    window = WindowConfig(iterations=config.iterations, seed=config.seed)
    test, scored, skipped = score_attempts(ctx, config, log)
    report = summarise_backtest(scored, ctx)
    report["skipped"] = skipped
    report["config"] = config.to_dict()
    report["window_calibration"] = ctx.calibration.to_dict() if ctx.calibration else None
    report["stop_spread_s"] = ctx.stop_spread
    report["pace"] = {
        "race_window": ctx.pace.race_window,
        "pace_sd_s": round(ctx.pace.pace_sd_s, 4),
        **ctx.pace.source,
    }
    report["benchmark"] = benchmark(ctx, test.row(0, named=True), window) if test.height else {}
    report["targets"] = check_targets(report)
    return report, scored


def benchmark(
    ctx: BacktestContext, attempt: dict[str, Any], window: WindowConfig
) -> dict[str, Any]:
    """Seconds for one evaluation: the candidate laps x (cover, stay) scenarios.

    Every candidate lap from the attempt's lap on is scored, whatever the rival's
    plan, with one simulated distance for all (as :meth:`PitWindowEvaluator.undercut`).
    """
    lap, total = int(attempt["lap"]), int(attempt["total_laps"])
    rows = ctx.features.filter(pl.col("session_id") == attempt["session_id"])
    snapshot = snapshot_from_features(rows, lap - 1, total)
    plans = _assumed_plans(ctx, snapshot, rows)
    evaluator = _evaluator(ctx, snapshot, plans, window, ctx.response)
    laps = [x for x in range(lap, lap + window.candidate_laps) if x < total - 2]
    horizon = min(max(laps) + 4, total)
    start = time.perf_counter()
    for x in laps:
        evaluator.undercut_option(attempt["attacker"], attempt["defender"], x, None, horizon)
    seconds = time.perf_counter() - start
    return {
        "seconds": round(seconds, 3),
        "candidate_laps": len(laps),
        "scenarios": 2 * len(laps),
        "iterations": window.iterations,
    }


__all__ = [
    "TARGETS",
    "BacktestConfig",
    "BacktestContext",
    "benchmark",
    "check_targets",
    "cross_season_scores",
    "labelled",
    "prepare",
    "run_backtest",
    "score_attempt",
    "score_attempts",
    "summarise_backtest",
]
