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
  response from the response model (what the evaluator knows live).

Baselines, fitted on the training attempts: the historical success rate and a
logistic regression on the gap alone.
"""

from __future__ import annotations

import time
from collections.abc import Callable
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
from apex.models.tyre_data import DRY_COMPOUNDS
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
from apex.strategy.pit_window import PitWindowEvaluator, WindowConfig

Log = Callable[[str], None]


@dataclass(frozen=True)
class BacktestConfig:
    """Seasons and simulation settings of the backtest."""

    train_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    iterations: int = 500
    seed: int = 7
    limit: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Every setting."""
        return {
            "train_seasons": list(self.train_seasons),
            "test_seasons": list(self.test_seasons),
            "iterations": self.iterations,
            "seed": self.seed,
            "limit": self.limit,
        }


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

    def gap_logistic(self, gap: np.ndarray) -> np.ndarray:
        """The gap-only baseline."""
        z = self.gap_coef[0] + self.gap_coef[1] * gap
        return np.asarray(1.0 / (1.0 + np.exp(-z)), dtype=np.float64)


def labelled(attempts: pl.DataFrame) -> pl.DataFrame:
    """Green attempts with a defined outcome."""
    return attempts.filter(pl.col("green") & pl.col("success").is_not_null())


def prepare(
    engine: Engine, data_dir: Path, config: BacktestConfig, log: Log = print
) -> BacktestContext:
    """Fit every component on the training seasons and load the test races."""
    seasons = tuple(sorted(set(config.train_seasons) | set(config.test_seasons)))
    sim_config = SimulationConfig(
        train_seasons=config.train_seasons, test_seasons=config.test_seasons
    )
    inputs = load_inputs(engine, data_dir, sim_config)
    bundle = fit_bundle(engine, data_dir, inputs, sim_config, log=log)
    log("fitting the tyre curve and pace window")
    train_laps, _ = load_pace_laps(data_dir / "processed", config.train_seasons)
    pace = RacePace.fit(train_laps)
    log("building undercut attempts and fitting the response model and baselines")
    attempts = load_attempts(data_dir, seasons)
    train = attempts.filter(pl.col("season").is_in(list(config.train_seasons)))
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
    spread = lane_spread(aux_data.load_pit_stops(engine, config.train_seasons))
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
    return PitWindowEvaluator(setup, response, window)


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

    calibration = ctx.bundle.calibration
    fractions = calibration.strategies.get(snapshot.circuit_id, calibration.default_strategy)
    plan = plan_for(fractions, total)
    assumed = {c.driver_id: remaining_plan(c, plan, lap - 1, total) for c in snapshot.cars}
    predicted = _evaluator(ctx, snapshot, assumed, window, ctx.response)
    option = predicted.undercut_option(attacker, defender, lap, compound)
    return {
        "session_id": session,
        "lap": lap,
        "attacker": attacker,
        "defender": defender,
        "gap_s": attempt["gap_s"],
        "success": bool(attempt["success"]),
        "response": bool(attempt["response"]),
        "gap_change_s": attempt["gap_change_s"],
        "p_known": outcome.p_ahead,
        "gain_known_s": outcome.gain_s,
        "p_predicted": option.p_gain,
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
    "near_gap_logistic": "known setting: Brier at most 0.005 above the gap-only logistic",
    "ece": "calibration error at most 0.05 (both settings)",
    "confident": "where P >= 0.5: realised rate within 10 points of the mean P (both settings)",
    "speed": "one undercut window (8 laps x 2 responses x 500 iterations) under 2 s",
}


def check_targets(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each target of the milestone plan: met or not, with the numbers."""
    rate = report["rate"]
    out: dict[str, dict[str, Any]] = {}
    for setting in ("evaluator_known", "evaluator_predicted"):
        row = report[setting]
        conf = row["confident"]
        out[f"beats_rate/{setting}"] = {
            "met": row["brier"] < rate["brier"] and row["log_loss"] < rate["log_loss"],
            "value": [row["brier"], row["log_loss"]],
            "reference": [rate["brier"], rate["log_loss"]],
        }
        out[f"ece/{setting}"] = {
            "met": row["ece"] <= 0.05,
            "value": row["ece"],
            "noise_floor": row["ece_floor"],
        }
        out[f"confident/{setting}"] = {
            "met": conf["n"] > 0 and abs(conf["observed"] - conf["mean_prediction"]) <= 0.10,
            "value": conf,
        }
    known, gap = report["evaluator_known"], report["gap_logistic"]
    out["near_gap_logistic"] = {
        "met": known["brier"] <= gap["brier"] + 0.005,
        "value": known["brier"],
        "reference": gap["brier"],
    }
    seconds = report.get("benchmark", {}).get("seconds")
    out["speed"] = {"met": seconds is not None and seconds < 2.0, "value": seconds}
    return out


def run_backtest(
    engine: Engine, data_dir: Path, config: BacktestConfig, log: Log = print
) -> tuple[dict[str, Any], pl.DataFrame]:
    """Fit on the training seasons, score every test attempt, summarise."""
    ctx = prepare(engine, data_dir, config, log)
    test = labelled(ctx.attempts.filter(pl.col("season").is_in(list(config.test_seasons))))
    test = test.filter(pl.col("lap") >= 3)
    if config.limit is not None:
        test = test.head(config.limit)
    window = WindowConfig(iterations=config.iterations, seed=config.seed)
    rows, skipped = [], []
    log(f"scoring {test.height} attempts")
    for attempt in test.iter_rows(named=True):
        try:
            rows.append(score_attempt(ctx, attempt, window))
        except (LookupError, ValueError) as error:
            skipped.append(f"{attempt['session_id']} lap {attempt['lap']}: {error}")
    scored = pl.DataFrame(rows)
    report = summarise_backtest(scored, ctx)
    report["skipped"] = skipped
    report["config"] = config.to_dict()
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
    calibration = ctx.bundle.calibration
    fractions = calibration.strategies.get(snapshot.circuit_id, calibration.default_strategy)
    plan = plan_for(fractions, total)
    plans = {c.driver_id: remaining_plan(c, plan, lap - 1, total) for c in snapshot.cars}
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
    "labelled",
    "prepare",
    "run_backtest",
    "score_attempt",
    "summarise_backtest",
]
