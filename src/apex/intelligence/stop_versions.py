"""Choosing a more honest stop forecast (Milestones 27 and 28).

Milestone 27 (``docs/models/stop-forecast.md``): :func:`choose`. Milestone 28
(``docs/models/close-racing.md``): :func:`choose_gap`.

Each of 2023 and 2024 is forecast from the other. First the terms for first laps of a
neutralisation are tried, then the corrections of the stop chance, each against the
version chosen so far.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from apex.features.store import scan_lap_features
from apex.intelligence.rival_eval import Plans, forecast_rows, score_season
from apex.models.stop_policy import CORRECTIONS, GAPS, StopPolicy

SEASONS = (2023, 2024)
MIN_GAIN = 0.005
"""Least relative gain in log loss that replaces the version chosen so far."""
TARGET_HORIZONS = (3, 5)
HIGH = 0.3
EPS = 1e-6
NO_PLANS: Plans = ({}, [(0.0, "medium")])
"""The usual plans are not compared here; the scoring only needs something to read."""


def log_losses(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Log loss of each forecast."""
    p = np.clip(p, EPS, 1 - EPS)
    return np.asarray(-(y * np.log(p) + (1 - y) * np.log(1 - p)))


def compare(
    new: np.ndarray, old: np.ndarray, groups: np.ndarray, min_gain: float = MIN_GAIN
) -> dict[str, Any]:
    """Losses of two versions on the same forecasts, over all and per race."""
    names = np.unique(groups)
    better = [float(new[groups == g].mean()) < float(old[groups == g].mean()) for g in names]
    gain = 1.0 - float(new.mean()) / float(old.mean())
    share = float(np.mean(better))
    return {
        "old": round(float(old.mean()), 5),
        "new": round(float(new.mean()), 5),
        "gain": round(gain, 5),
        "races": len(names),
        "better_in": round(share, 3),
        "takes_over": bool(gain >= min_gain and share > 0.5),
    }


def window_loss(scores: pl.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """``(loss, race)``: mean log loss of a stop within 3 and 5 laps, where both are known."""
    known = scores.filter(
        pl.all_horizontal(pl.col(f"stopped_{h}").is_not_nan() for h in TARGET_HORIZONS)
    )
    losses = [
        log_losses(known[f"stopped_{h}"].to_numpy(), known[f"updated_{h}"].to_numpy())
        for h in TARGET_HORIZONS
    ]
    return np.mean(losses, axis=0), known["event_id"].to_numpy()


def high_chances(scores: pl.DataFrame, horizon: int) -> dict[str, Any]:
    """Forecast and real share of the stop chances above :data:`HIGH`."""
    part = scores.filter(
        pl.col(f"stopped_{horizon}").is_not_nan() & (pl.col(f"updated_{horizon}") > HIGH)
    )
    if part.is_empty():
        return {"n": 0}
    return {
        "n": part.height,
        "races": part["event_id"].n_unique(),
        "forecast": round(float(part[f"updated_{horizon}"].to_numpy().mean()), 4),
        "real": round(float(part[f"stopped_{horizon}"].to_numpy().mean()), 4),
    }


def choose(
    by_season: Mapping[int, pl.DataFrame],
) -> dict[str, Any]:
    """Both steps of the selection on :func:`forecast_rows` per season (two seasons)."""
    if len(by_season) != 2:
        raise ValueError("the selection needs exactly two seasons")
    a, b = sorted(by_season)
    folds = [(by_season[b], by_season[a]), (by_season[a], by_season[b])]

    losses: dict[bool, list[np.ndarray]] = {False: [], True: []}
    groups, chances = [], []
    for train, test in folds:
        part = test.filter(pl.col("status").is_in(["sc_first", "vsc_first"]))
        y = part["pits"].to_numpy().astype(float)
        table = part.select("status", pits=pl.col("pits").cast(pl.Float64))
        for first in (False, True):
            p = StopPolicy(first=first).fit(train).predict(part)
            losses[first].append(log_losses(y, p))
            table = table.with_columns(pl.Series("first" if first else "shared", p))
        groups.append(part["event_id"].to_numpy())
        chances.append(table)
    step1 = compare(
        np.concatenate(losses[True]), np.concatenate(losses[False]), np.concatenate(groups)
    )
    step1["mean_chance"] = pl.concat(chances).group_by("status").mean().sort("status").to_dicts()
    first = bool(step1["takes_over"])

    def scored(version: str, own_first: bool) -> pl.DataFrame:
        parts = []
        for train, test in folds:
            policy = StopPolicy(first=own_first).fit(train).correct(train, version)
            parts.append(score_season(train, test, NO_PLANS, policy))
        return pl.concat(parts, how="vertical_relaxed")

    tables = {v: scored(v, first) for v in CORRECTIONS}
    chosen, step2 = "present", {}
    for version in CORRECTIONS[1:]:
        new, races = window_loss(tables[version])
        old, _ = window_loss(tables[chosen])
        step2[version] = {"against": chosen, **compare(new, old, races)}
        if step2[version]["takes_over"]:
            chosen = version
    return {
        "first_lap_terms": step1,
        "corrections": step2,
        "high_chances": {
            v: {f"within_{h}": high_chances(t, h) for h in TARGET_HORIZONS}
            for v, t in tables.items()
        },
        "chosen": {"first": first, "correction": chosen},
        "goes_on": first or chosen != "present",
    }


def choose_gap(by_season: Mapping[int, pl.DataFrame]) -> dict[str, Any]:
    """The close-racing terms, in :data:`GAPS` order, each against the version chosen so far."""
    if len(by_season) != 2:
        raise ValueError("the selection needs exactly two seasons")
    a, b = sorted(by_season)
    folds = [(by_season[b], by_season[a]), (by_season[a], by_season[b])]

    def scored(gap: str) -> pl.DataFrame:
        parts = [
            score_season(train, test, NO_PLANS, StopPolicy(gap=gap).fit(train))
            for train, test in folds
        ]
        return pl.concat(parts, how="vertical_relaxed")

    tables = {g: scored(g) for g in GAPS}
    chosen, steps = "none", {}
    for gap in GAPS[1:]:
        new, races = window_loss(tables[gap])
        old, _ = window_loss(tables[chosen])
        steps[gap] = {"against": chosen, **compare(new, old, races)}
        if steps[gap]["takes_over"]:
            chosen = gap
    return {
        "versions": steps,
        "high_chances": {
            g: {f"within_{h}": high_chances(t, h) for h in TARGET_HORIZONS}
            for g, t in tables.items()
        },
        "chosen": chosen,
        "goes_on": chosen != "none",
    }


def _rows(data_dir: Path) -> dict[int, pl.DataFrame]:
    by_season = {}
    for season in SEASONS:
        features = scan_lap_features(data_dir / "processed", (season,))
        by_season[season] = forecast_rows(features.filter(pl.col("session_type") == "R").collect())
    return by_season


def compare_gaps(data_dir: Path) -> dict[str, Any]:
    """:func:`choose_gap` on the stored laps of :data:`SEASONS`."""
    return choose_gap(_rows(data_dir))


def compare_versions(data_dir: Path) -> dict[str, Any]:
    """:func:`choose` on the stored laps of :data:`SEASONS`."""
    return choose(_rows(data_dir))


__all__ = [
    "choose",
    "choose_gap",
    "compare",
    "compare_gaps",
    "compare_versions",
    "high_chances",
    "log_losses",
    "window_loss",
]
