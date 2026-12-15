"""What the second of two teammates loses when both stop on the same lap (decision T1).

A team has one pit box. The second car waits in the lane, or is held back on track before
it so that it does not have to. Pit-lane time shows only the first part, so the model works
on the gap between the two cars when they leave the pits:

    gap at pit exit = max(gap before the stops, separation)

``separation`` is the one parameter: the shortest time between two teammates' exits. It is
chosen by the mean absolute error of the exit gap over :data:`GRID`. The baseline is no
extra loss (separation 0).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.models.aux_data import load_pit_exits

GRID = tuple(round(0.25 * k, 2) for k in range(49))
"""Separations compared: 0 to 12 s."""
MAX_GAP_S = 30.0
"""Cars further apart do not meet in the pits."""
MAX_LANE_S = 60.0
"""Longer passages are repairs, penalties or red flags."""
MIN_PAIRS = 10


def double_stops(stops: pl.DataFrame, features: pl.DataFrame) -> pl.DataFrame:
    """Teammates who stopped on the same lap, the car ahead first.

    Args:
        stops: :func:`apex.models.aux_data.load_pit_exits`.
        features: Lap features of the same races.

    Returns:
        ``session_id, season, lap, first, second, line_gap_s`` (at the start of the
        in-lap), ``exit_gap_s`` and ``neutral``. Red-flag laps are left out.
    """
    state = features.select(
        "session_id",
        "driver_id",
        "lap",
        "season",
        "gap_to_leader_at_line_ms",
        status="label_track_status_worst",
    )
    timed = stops.filter(pl.col("lane_s") < MAX_LANE_S).join(
        state, on=["session_id", "driver_id", "lap"], how="inner"
    )
    pairs = timed.join(timed, on=["session_id", "team_id", "lap"], suffix="_2").with_columns(
        line_gap_s=(pl.col("gap_to_leader_at_line_ms_2") - pl.col("gap_to_leader_at_line_ms"))
        / 1000.0,
        exit_gap_s=(pl.col("exit_utc_2") - pl.col("exit_utc")).dt.total_milliseconds() / 1000.0,
    )
    return (
        pairs.filter(
            (pl.col("line_gap_s") > 0)
            & (pl.col("line_gap_s") < MAX_GAP_S)
            & (pl.col("exit_gap_s") > 0)
            & pl.col("status").is_not_null()
            & (pl.col("status") != "red")
        )
        .select(
            "session_id",
            "season",
            "lap",
            first="driver_id",
            second="driver_id_2",
            line_gap_s="line_gap_s",
            exit_gap_s="exit_gap_s",
            neutral=pl.col("status") != "green",
        )
        .sort("session_id", "lap", "first")
    )


def load_double_stops(engine: Engine, data_dir: Path, seasons: Sequence[int]) -> pl.DataFrame:
    """:func:`double_stops` of every race of the seasons."""
    features = (
        scan_lap_features(data_dir / "processed", tuple(seasons))
        .filter(pl.col("session_type") == "R")
        .collect()
    )
    return double_stops(load_pit_exits(engine, seasons), features)


def separation_error(pairs: pl.DataFrame, separation_s: float) -> float:
    """Mean absolute error of the predicted exit gap (s)."""
    predicted = np.maximum(pairs["line_gap_s"].to_numpy(), separation_s)
    return float(np.abs(pairs["exit_gap_s"].to_numpy() - predicted).mean())


def fit_separation(pairs: pl.DataFrame) -> float:
    """The separation with the smallest error (the smaller one on a tie).

    Raises:
        ValueError: with fewer than :data:`MIN_PAIRS` double stops.
    """
    if pairs.height < MIN_PAIRS:
        raise ValueError(f"{pairs.height} double stops are too few to fit a separation")
    return min(GRID, key=lambda s: (round(separation_error(pairs, s), 9), s))


def evaluate_separation(pairs: pl.DataFrame, train: Sequence[int]) -> dict[str, Any]:
    """Fit on the ``train`` seasons and score the others against no extra loss."""
    known = pl.col("season").is_in(list(train))
    fitted = fit_separation(pairs.filter(known))
    test = pairs.filter(~known)
    close = test.filter(pl.col("line_gap_s") < fitted)
    return {
        "separation_s": fitted,
        "train_pairs": pairs.height - test.height,
        "test_pairs": test.height,
        "mae_s": round(separation_error(test, fitted), 3),
        "mae_no_extra_loss_s": round(separation_error(test, 0.0), 3),
        "close_pairs": close.height,
        "close_mae_s": round(separation_error(close, fitted), 3) if close.height else None,
        "close_mae_no_extra_loss_s": round(separation_error(close, 0.0), 3)
        if close.height
        else None,
    }


__all__ = [
    "GRID",
    "double_stops",
    "evaluate_separation",
    "fit_separation",
    "load_double_stops",
    "separation_error",
]
