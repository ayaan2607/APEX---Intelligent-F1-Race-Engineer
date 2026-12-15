"""Training and evaluation data for the pace model (M02), from the lap feature set.

The pace model predicts a car's next lap time when the previous lap ends. Its
inputs are the lap's as-of features (tyre age, compound, lap number, traffic and
track temperature at the cutoff, whether the previous lap ran under green) and the
car's own earlier clean laps in the race. History columns are built only from
earlier rows (``shift(1)``): a lap's own time never reaches its prediction, and a
lap's time only reaches later laps' predictions.

The laps are those of the tyre model (:func:`apex.models.tyre_data.prepare_laps`):
clean laps of dry races. Whether an earlier lap was clean is judged from the race
control messages of that lap, all issued before the lap ended.
"""

from __future__ import annotations

import numpy as np
import polars as pl
from numpy.typing import NDArray

from apex.models.tyre_data import PreparedLaps, prepare_laps

STINT_WINDOW = 3
SPREAD_WINDOW = 5
LAST_LAP_CLIP_S = 3.0

FloatArray = NDArray[np.float64]


def prepare_pace_laps(features: pl.LazyFrame) -> PreparedLaps:
    """Clean dry race laps with ``last_lap_green`` (the tyre laps plus one column).

    ``last_lap_green`` is the as-of flag of the feature store (null when unknown).
    """
    prepared = prepare_laps(features)
    extra = (
        features.filter(pl.col("session_type") == "R")
        .select(
            "session_id",
            "driver_id",
            pl.col("lap").cast(pl.Int64),
            pl.col("last_lap_green"),
            pl.col("order_at_line").cast(pl.Int64),
        )
        .collect()
    )
    laps = prepared.laps.join(extra, on=["session_id", "driver_id", "lap"], how="left")
    return PreparedLaps(
        laps=laps.sort("session_id", "driver_id", "lap"), excluded=prepared.excluded
    )


def with_history(laps: pl.DataFrame, race_window: int) -> pl.DataFrame:
    """Add history columns computed from each car's earlier clean laps in the race.

    ``laps`` needs ``y`` (lap time, s) and ``r`` (lap time minus the tyre model's
    value, s). Added columns (null when there is no such earlier lap):

    * ``race_n`` / ``stint_n``: earlier clean laps in the race / stint.
    * ``b0``: median time of the last 3 clean laps of the stint, or of the race
      when the stint has none (the persistence baseline).
    * ``r_stint`` / ``r_race``: median ``r`` of the last 3 laps of the stint /
      ``race_window`` laps of the race.
    * ``last_r``: ``r`` of the previous lap, only when that lap was clean.
    * ``spread``: interquartile range of ``r`` over the last 5 clean laps.

    Returns:
        The rows sorted by session, driver and lap.
    """
    if race_window < 1:
        raise ValueError("race_window must be at least 1")

    def prev_median(column: str, window: int, by: str) -> pl.Expr:
        return pl.col(column).shift(1).rolling_median(window, min_samples=1).over(by)

    def prev_quantile(q: float) -> pl.Expr:
        return (
            pl.col("r")
            .shift(1)
            .rolling_quantile(q, window_size=SPREAD_WINDOW, min_samples=2)
            .over("group")
        )

    ordered = laps.sort("group", "lap")
    return (
        ordered.with_columns(
            race_n=pl.int_range(pl.len()).over("group"),
            stint_n=pl.int_range(pl.len()).over("stint"),
            b0_stint=prev_median("y", STINT_WINDOW, "stint"),
            b0_race=prev_median("y", STINT_WINDOW, "group"),
            r_stint=prev_median("r", STINT_WINDOW, "stint"),
            r_race=prev_median("r", race_window, "group"),
            last_r=pl.when((pl.col("lap") - pl.col("lap").shift(1)).over("group") == 1).then(
                pl.col("r").shift(1).over("group")
            ),
            spread=prev_quantile(0.75) - prev_quantile(0.25),
        )
        .with_columns(
            b0=pl.when(pl.col("stint_n") > 0).then("b0_stint").otherwise("b0_race"),
        )
        .drop("b0_stint", "b0_race")
        .sort("session_id", "driver_id", "lap")
    )


def reference(laps: pl.DataFrame) -> FloatArray:
    """Tyre-adjusted reference level: the stint median, else the race median."""
    has_stint = (laps["stint_n"] > 0).to_numpy()
    stint = laps["r_stint"].fill_null(np.nan).to_numpy()
    race = laps["r_race"].fill_null(np.nan).to_numpy()
    return np.asarray(np.where(has_stint, stint, race), dtype=np.float64)


CORRECTION_TERMS = (
    "race_minus_stint",
    "last_lap",
    "after_neutral",
    "first_lap_of_stint",
    "second_lap_of_stint",
    "traffic_1s",
    "traffic_2s",
    "constant",
)


def correction_design(laps: pl.DataFrame) -> FloatArray:
    """Design matrix of the linear correction to the reference (:data:`CORRECTION_TERMS`).

    * race_minus_stint: race median minus stint median (0 without stint history).
    * last_lap: the previous lap's ``r`` minus the reference, clipped to ±3 s
      (0 when the previous lap was not clean).
    * after_neutral: the previous lap was not run under green (as known at the cutoff).
    * first/second_lap_of_stint: no / one earlier clean lap in the stint.
    """
    base = reference(laps)
    has_stint = (laps["stint_n"] > 0).to_numpy()
    race = laps["r_race"].fill_null(np.nan).to_numpy()
    last = laps["last_r"].fill_null(np.nan).to_numpy()
    last_known = ~np.isnan(last)
    columns = [
        np.where(has_stint, race - base, 0.0),
        np.where(
            last_known, np.clip(np.nan_to_num(last) - base, -LAST_LAP_CLIP_S, LAST_LAP_CLIP_S), 0.0
        ),
        (~laps["last_lap_green"].fill_null(True)).to_numpy(),
        (laps["stint_n"] == 0).to_numpy(),
        (laps["stint_n"] == 1).to_numpy(),
        laps["traffic_1s"].to_numpy(),
        laps["traffic_2s"].to_numpy(),
        np.ones(laps.height),
    ]
    return np.column_stack(columns).astype(np.float64)


SCALE_TERMS = (
    "log_spread",
    "first_lap_of_stint",
    "second_lap_of_stint",
    "after_neutral",
    "traffic_1s",
    "traffic_2s",
    "opening_laps",
    "constant",
)
SPREAD_FLOOR_S = 0.05
SPREAD_CEILING_S = 10.0
OPENING_LAP_MAX = 5


def scale_design(laps: pl.DataFrame, default_spread: float) -> FloatArray:
    """Design matrix of the log-scale model (:data:`SCALE_TERMS`).

    ``default_spread`` replaces an unknown spread (fewer than 2 earlier laps).
    """
    spread = laps["spread"].fill_null(default_spread).fill_nan(default_spread).to_numpy()
    columns = [
        np.log(np.clip(spread, SPREAD_FLOOR_S, SPREAD_CEILING_S)),
        (laps["stint_n"] == 0).to_numpy(),
        (laps["stint_n"] == 1).to_numpy(),
        (~laps["last_lap_green"].fill_null(True)).to_numpy(),
        laps["traffic_1s"].to_numpy(),
        laps["traffic_2s"].to_numpy(),
        (laps["lap"] <= OPENING_LAP_MAX).to_numpy(),
        np.ones(laps.height),
    ]
    return np.column_stack(columns).astype(np.float64)


__all__ = [
    "CORRECTION_TERMS",
    "SCALE_TERMS",
    "STINT_WINDOW",
    "correction_design",
    "prepare_pace_laps",
    "reference",
    "scale_design",
    "with_history",
]
