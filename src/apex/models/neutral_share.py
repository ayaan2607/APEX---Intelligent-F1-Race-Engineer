"""Design check of the in-season share of a neutralised stop (Milestone 23, decision N7).

Each race of a season is predicted with a pit-loss model fitted on the seasons before it, once
unchanged (``old``) and once per prior weight ``k`` with its neutralised share updated from the
season's earlier races (:meth:`PitLossModel.with_season`). Only races with a neutralised stop
count, and the loss of a race is the mean absolute error of its neutralised stops.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import polars as pl

from apex.models.pit_loss import PitLossModel

Log = Callable[[str], None]
MARGIN = 0.005
OLD = "old"


def _event(frame: pl.DataFrame) -> pl.DataFrame:
    if "event_id" in frame.columns:
        return frame
    return frame.with_columns(event_id=pl.col("session_id").str.slice(0, 7))


def check_share(
    stops: pl.DataFrame,
    season: int,
    prior_stops: Sequence[float],
    split: bool = False,
    log: Log = print,
) -> pl.DataFrame:
    """Loss per race with a neutralised stop, for ``old`` and every ``k``.

    Args:
        stops: Stop rows (:func:`apex.models.pit_loss.stop_losses`), every season from 2018.
        season: The season to predict, race by race.
        prior_stops: Weights ``k`` of the fitted share.
        split: Fit and update a share each for a safety car and a VSC.
        log: Progress callback.

    Returns:
        ``event_id, stops, green_stops, old, k_<k>...`` (seconds), in race order.
    """
    stops = _event(stops)
    history = stops.filter(pl.col("season") < season)
    current = stops.filter(pl.col("season") == season)
    old = PitLossModel("circuit", recency=1.0, split=split)
    old.fit(history)
    rows: list[dict[str, Any]] = []
    for event in sorted(set(current["event_id"].to_list())):
        race = current.filter(pl.col("event_id") == event)
        neutral = race.filter(pl.col("condition") == "neutralised")
        if neutral.height == 0:
            continue
        seen = current.filter(pl.col("event_id") < event)
        truth = neutral["loss"].to_numpy()
        row: dict[str, Any] = {
            "event_id": event,
            "stops": neutral.height,
            "green_stops": race.height - neutral.height,
            OLD: float(np.mean(np.abs(truth - old.predict(neutral)))),
        }
        for k in prior_stops:
            model = old.with_season(seen, k)
            row[f"k_{k:g}"] = float(np.mean(np.abs(truth - model.predict(neutral))))
        rows.append(row)
        log(f"neutral share {season}: {event}, {neutral.height} neutralised stops")
    return pl.DataFrame(rows)


def compare(races: pl.DataFrame, column: str, against: str = OLD) -> dict[str, Any]:
    """Mean loss, relative change and races better / tied / worse of ``column``."""
    a = races[column].to_numpy()
    b = races[against].to_numpy()
    tol = 1e-9
    return {
        "races": int(a.size),
        "mean": float(a.mean()) if a.size else float("nan"),
        "against": float(b.mean()) if b.size else float("nan"),
        "change": float(a.mean() / b.mean() - 1.0) if a.size else float("nan"),
        "better": int((a < b - tol).sum()),
        "tied": int((np.abs(a - b) <= tol).sum()),
        "worse": int((a > b + tol).sum()),
    }


def passes(result: dict[str, Any], margin: float = MARGIN) -> bool:
    """The design rule: at least ``margin`` lower mean loss and better in more than half."""
    return bool(result["change"] <= -margin and result["better"] * 2 > result["races"])


def choose_share(races: pl.DataFrame, margin: float = MARGIN) -> str:
    """The passing ``k_`` column with the lowest mean loss, or ``old``."""
    passing = {
        c: compare(races, c)["mean"]
        for c in races.columns
        if c.startswith("k_") and passes(compare(races, c), margin)
    }
    return min(passing, key=lambda c: passing[c]) if passing else OLD


__all__ = ["MARGIN", "OLD", "check_share", "choose_share", "compare", "passes"]
