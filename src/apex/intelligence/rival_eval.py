"""How well the next stop of each car is forecast (decision C2).

Every car-lap of a dry race is one forecast, made from what was known at the end of the
lap before (:mod:`apex.models.stop_forecast`). Scored:

* whether the car stopped within the next 1, 3, 5 or 10 laps;
* the lap of its next stop, if it did stop again, against the circuit's usual plan;
* the tyre fitted, against always naming the most common one.

Car-laps of one race are strongly dependent, so differences are given with intervals
that resample whole races. A window is scored only if its outcome is known: windows cut
short by a retirement, or with a red flag before any stop, are left out and counted.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.models.race_data import load_results, load_strategies
from apex.models.response import binary_report
from apex.models.stop_forecast import (
    HORIZONS,
    NeutralRates,
    StopForecaster,
    race_offset,
    situations,
)
from apex.models.stop_policy import COMPOUNDS, StopPolicy, stop_rows
from apex.simulation.setup import common_strategies, plan_for
from apex.simulation.snapshot import OVERDUE_LAPS
from apex.strategy.decision_eval import clustered_interval

EPS = 1e-6
MAX_ECE = 0.03
"""Declared limit of the average gap between predicted and real stop rates."""
Plans = tuple[dict[str, list[tuple[float, str]]], list[tuple[float, str]]]
"""Usual plan per circuit, and over all circuits."""


def forecast_rows(features: pl.DataFrame) -> pl.DataFrame:
    """:func:`~apex.models.stop_policy.stop_rows` with what came next.

    Adds ``next_stop`` (lap of the next stop, null if none), ``next_tyre``,
    and ``known_until``: the last lap up to which "no stop yet" is known.
    """
    rows = stop_rows(features)
    races = features.filter(pl.col("session_id").is_in(rows["session_id"].unique().to_list()))
    car = ["session_id", "driver_id"]
    laps = races.sort(*car, "lap").with_columns(
        last=pl.col("lap").max().over(car),
        after=pl.col("label_compound").shift(-1).over(car),
    )
    red = (
        laps.filter(pl.col("label_track_status_worst") == "red")
        .group_by("session_id")
        .agg(pl.col("lap").unique().alias("red_laps"))
    )
    stops = (
        # A car that pits and never comes back retired; it did not choose a stop.
        laps.filter(pl.col("label_is_pit_in_lap") & (pl.col("lap") < pl.col("last")))
        .group_by(car)
        .agg(pl.col("lap").alias("stop_laps"), pl.col("after").alias("stop_tyres"))
    )
    facts = laps.select(*car, "lap", "last")
    joined = (
        rows.join(facts, on=[*car, "lap"], how="left")
        .join(stops, on=car, how="left")
        .join(red, on="session_id", how="left")
    )
    next_stop, next_tyre, known = [], [], []
    for r in joined.iter_rows(named=True):
        ahead = [k for k, s in enumerate(r["stop_laps"] or []) if s >= r["lap"]]
        stop = r["stop_laps"][ahead[0]] if ahead else None
        reds = [n for n in r["red_laps"] or [] if n >= r["lap"]]
        limit = min(r["last"], min(reds) - 1 if reds else r["last"])
        if stop is not None and stop > limit:
            stop = None
        next_stop.append(stop)
        next_tyre.append(r["stop_tyres"][ahead[0]] if stop is not None else None)
        known.append(limit)
    return joined.drop("stop_laps", "stop_tyres", "red_laps", "last").with_columns(
        next_stop=pl.Series(next_stop, dtype=pl.Int64),
        next_tyre=pl.Series(next_tyre, dtype=pl.String),
        known_until=pl.Series(known, dtype=pl.Int64),
    )


def planned_stop(plans: Plans, row: dict[str, Any]) -> int | None:
    """Next stop by the circuit's usual plan; an overdue one is ``OVERDUE_LAPS`` ahead."""
    by_circuit, default = plans
    total, lap = row["total_laps"], row["lap"] - 1
    plan = plan_for(by_circuit.get(row["circuit_id"], default), total)
    later = plan[row["stops"] + 1 :]
    if not later:
        return None
    stop = later[0].lap if later[0].lap > lap else lap + OVERDUE_LAPS
    return stop if stop < total else None


def _rate_within(train: pl.DataFrame, horizon: int) -> dict[str, float]:
    """Share of training car-laps with a stop within ``horizon``, per status known."""
    known = _outcome(train, horizon)
    status = train["status"].str.replace("_first", "").to_numpy()
    status = np.where(
        np.char.endswith(train["status"].to_numpy().astype(str), "_first"), "green", status
    )
    ok = ~np.isnan(known)
    overall = float(known[ok].mean())
    return {
        s: float((known[ok & (status == s)].sum() + overall) / ((ok & (status == s)).sum() + 1))
        for s in ("green", "sc", "vsc")
    }


def _outcome(rows: pl.DataFrame, horizon: int) -> np.ndarray:
    """1 / 0: a stop within ``horizon`` laps; NaN when not known."""
    end = np.minimum(rows["lap"].to_numpy() + horizon - 1, rows["total_laps"].to_numpy())
    stop = rows["next_stop"].cast(pl.Float64).fill_null(np.inf).to_numpy()
    unknown = (stop > end) & (rows["known_until"].to_numpy() < end)
    return np.where(unknown, np.nan, (stop <= end).astype(float))


def score_season(
    train: pl.DataFrame, test: pl.DataFrame, plans: Plans, policy: StopPolicy | None = None
) -> pl.DataFrame:
    """One row per car-lap of ``test`` with every forecast and outcome.

    The policy and rates are fitted on ``train``. ``policy`` is the forecast from them
    alone; ``updated`` also learns from the laps of the race that every car has completed.
    Another ``policy`` fitted on ``train`` can be given.
    """
    policy = policy or StopPolicy().fit(train)
    rates = NeutralRates.fit(train)
    base = {h: _rate_within(train, h) for h in HORIZONS}
    common = train.filter(pl.col("pits"))["next_compound"].drop_nulls().mode().sort()[0]
    parts = []
    for event_id in sorted(test["event_id"].unique().to_list()):
        rows = test.filter(pl.col("event_id") == event_id)
        forecaster = StopForecaster(policy, rates)
        last = int(rows["total_laps"][0])
        offsets = [race_offset(policy, rows, lap) for lap in range(last + 1)]
        out: dict[str, list[Any]] = {
            "plan_stop": [],
            "forecast_stop": [],
            "tyre": [],
            "common": [],
        }
        for h in HORIZONS:
            for name in ("rate", "policy", "updated"):
                out[f"{name}_{h}"] = []
        for car, row in zip(situations(rows), rows.iter_rows(named=True), strict=True):
            a = forecaster.forecast(car)
            b = forecaster.forecast(car, offsets[max(car.lap - 1, 0)])
            for h in HORIZONS:
                out[f"rate_{h}"].append(base[h][car.status])
                out[f"policy_{h}"].append(a.within(h))
                out[f"updated_{h}"].append(b.within(h))
            out["plan_stop"].append(planned_stop(plans, row))
            out["forecast_stop"].append(b.quantile(0.5))
            out["tyre"].append(max(b.tyre, key=lambda c: b.tyre[c]) if b.tyre else None)
            out["common"].append(common)
        parts.append(
            rows.with_columns(
                **{k: pl.Series(v, strict=False) for k, v in out.items()},
                **{f"stopped_{h}": pl.Series(_outcome(rows, h)) for h in HORIZONS},
            )
        )
    return pl.concat(parts, how="vertical_relaxed")


def _loss(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    p = np.clip(p, EPS, 1 - EPS)
    return np.asarray(-(y * np.log(p) + (1 - y) * np.log(1 - p)))


def summarise(scores: pl.DataFrame) -> dict[str, Any]:
    """Every metric of :func:`score_season` rows, pooled."""
    out: dict[str, Any] = {"car_laps": scores.height, "races": scores["event_id"].n_unique()}
    for h in HORIZONS:
        y = scores[f"stopped_{h}"].to_numpy()
        ok = ~np.isnan(y)
        groups = scores["event_id"].to_numpy()[ok]
        table: dict[str, Any] = {"n": int(ok.sum()), "observed": round(float(y[ok].mean()), 4)}
        losses = {}
        for name in ("rate", "policy", "updated"):
            p = scores[f"{name}_{h}"].to_numpy()[ok]
            report = binary_report(y[ok], p)
            losses[name] = _loss(y[ok], p)
            table[name] = {
                "log_loss": report["log_loss"],
                "brier": report["brier"],
                "ece": report["ece"],
                "predicted": round(float(p.mean()), 4),
            }
        for other in ("rate", "policy"):
            gain = losses[other] - losses["updated"]
            low, high = clustered_interval(gain, groups)
            table[f"gain_on_{other}"] = [round(float(v), 5) for v in (gain.mean(), low, high)]
        out[f"within_{h}"] = table
    stopped = scores.filter(pl.col("next_stop").is_not_null())
    both = stopped.filter(
        pl.col("plan_stop").is_not_null() & pl.col("forecast_stop").is_not_null()
    )
    error = {
        k: (both[f"{k}_stop"] - both["next_stop"]).abs().to_numpy().astype(float)
        for k in ("plan", "forecast")
    }
    low, high = clustered_interval(error["plan"] - error["forecast"], both["event_id"].to_numpy())
    out["next_stop"] = {
        "n": both.height,
        "share_with_a_plan": round(both.height / max(stopped.height, 1), 3),
        "mae_plan": round(float(error["plan"].mean()), 3),
        "mae_forecast": round(float(error["forecast"].mean()), 3),
        "gain": [round(low, 3), round(high, 3)],
    }
    tyres = stopped.filter(
        pl.col("next_tyre").is_in(list(COMPOUNDS)) & pl.col("tyre").is_not_null()
    )
    right = {
        k: (tyres[k] == tyres["next_tyre"]).to_numpy().astype(float) for k in ("tyre", "common")
    }
    low, high = clustered_interval(right["tyre"] - right["common"], tyres["event_id"].to_numpy())
    out["next_tyre"] = {
        "n": tyres.height,
        "right": round(float(right["tyre"].mean()), 3),
        "most_common": round(float(right["common"].mean()), 3),
        "gain": [round(low, 3), round(high, 3)],
    }
    return out


def check_targets(scores: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The targets declared in the Milestone 15 plan, on one summary."""
    five, stop, tyre = scores["within_5"], scores["next_stop"], scores["next_tyre"]
    updated = five["updated"]
    return {
        "stop_beats_rate": {
            "met": updated["log_loss"] < five["rate"]["log_loss"],
            "value": updated["log_loss"],
            "reference": five["rate"]["log_loss"],
        },
        "stop_beats_policy": {
            "met": updated["log_loss"] < five["policy"]["log_loss"],
            "value": updated["log_loss"],
            "reference": five["policy"]["log_loss"],
        },
        "stop_calibration": {
            "met": updated["ece"] <= MAX_ECE,
            "value": updated["ece"],
            "reference": MAX_ECE,
        },
        "next_stop_lap": {
            "met": stop["mae_forecast"] < stop["mae_plan"],
            "value": stop["mae_forecast"],
            "reference": stop["mae_plan"],
        },
        "next_tyre": {
            "met": tyre["right"] > tyre["most_common"],
            "value": tyre["right"],
            "reference": tyre["most_common"],
        },
    }


def evaluate_rivals(
    engine: Engine, data_dir: Path, train_seasons: Sequence[int], test_seasons: Sequence[int]
) -> tuple[dict[str, Any], pl.DataFrame]:
    """Fit on the training seasons and score the test seasons: ``(report, scores)``."""

    def rows(seasons: Sequence[int]) -> pl.DataFrame:
        features = scan_lap_features(data_dir / "processed", tuple(seasons))
        return forecast_rows(features.filter(pl.col("session_type") == "R").collect())

    by_circuit, default, _ = common_strategies(
        load_strategies(engine, train_seasons), load_results(engine, train_seasons)
    )
    scores = score_season(rows(train_seasons), rows(test_seasons), (by_circuit, default))
    summary = summarise(scores)
    report = {
        "train_seasons": list(train_seasons),
        "test_seasons": list(test_seasons),
        "scores": summary,
        "targets": check_targets(summary),
    }
    return report, scores


__all__ = [
    "check_targets",
    "evaluate_rivals",
    "forecast_rows",
    "planned_stop",
    "score_season",
    "summarise",
]
