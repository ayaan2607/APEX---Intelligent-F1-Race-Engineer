"""Forecasts, prediction intervals and race-grouped validation for the tyre model.

Every split keeps whole races together: a model is never scored on a race any of
whose laps it was fitted on. Prediction intervals are calibrated on forecast errors
of races outside the fitted model's training data (inner race-grouped folds), per
horizon bucket, and scored on races used for neither fitting nor calibration.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.tyre import RelativeModel
from apex.models.tyre_data import ForecastTask, forecast_task

HORIZON_EDGES = (1, 6, 11, 21, 31)  # buckets 1-5, 6-10, 11-20, 21-30, 31+
LEVELS = (0.8, 0.95)

ModelFactory = Callable[[], RelativeModel]


def horizon_bucket(horizon: int) -> str:
    """Label of the horizon bucket a forecast distance falls into."""
    if horizon < HORIZON_EDGES[0]:
        raise ValueError(f"horizon {horizon} below {HORIZON_EDGES[0]}")
    for low, high in zip(HORIZON_EDGES, (*HORIZON_EDGES[1:], None), strict=True):
        if high is None or horizon < high:
            return f"{low}+" if high is None else f"{low}-{high - 1}"
    raise ValueError(f"horizon {horizon} below {HORIZON_EDGES[0]}")


BUCKETS = tuple(horizon_bucket(h) for h in HORIZON_EDGES)


def forecast(model: RelativeModel, task: ForecastTask) -> pl.DataFrame:
    """Forecast every target lap from its stint's anchor laps.

    ``pred = median(anchor time - m(anchor)) + m(target)``: the model only supplies
    the change from the anchor laps, so a driver's unknown base pace cancels; the
    median keeps one slow anchor lap (a mistake, damage) from moving the forecast.

    Args:
        model: A fitted model.
        task: Anchors and targets (:func:`forecast_task`).

    Returns:
        The targets with ``pred`` and ``error`` (actual - predicted), in seconds.
    """
    anchors = task.anchors.with_columns(m=pl.Series(model.relative(task.anchors)))
    reference = anchors.group_by("stint").agg(base=(pl.col("y") - pl.col("m")).median())
    targets = task.targets.with_columns(m=pl.Series(model.relative(task.targets)))
    return (
        targets.join(reference, on="stint", how="inner")
        .with_columns(pred=pl.col("base") + pl.col("m"))
        .with_columns(
            error=pl.col("y") - pl.col("pred"),
            bucket=pl.col("horizon").map_elements(horizon_bucket, return_dtype=pl.String),
        )
        .drop("m", "base")
    )


@dataclass
class HorizonIntervals:
    """Empirical error quantiles per horizon bucket (split-conformal style).

    ``bounds[bucket][level] = (low, high)`` are added to a forecast to give its
    central interval at that level.
    """

    bounds: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    @classmethod
    def calibrate(cls, errors: pl.DataFrame, levels: Sequence[float] = LEVELS) -> HorizonIntervals:
        """Quantiles of ``error`` per ``bucket`` with a finite-sample correction."""
        result = cls()
        for bucket in BUCKETS:
            values = np.sort(errors.filter(pl.col("bucket") == bucket)["error"].to_numpy())
            n = values.size
            result.counts[bucket] = int(n)
            if n == 0:
                continue
            result.bounds[bucket] = {}
            for level in levels:
                tail = (1.0 - level) / 2.0
                low_rank = max(math.floor((n + 1) * tail) - 1, 0)
                high_rank = min(math.ceil((n + 1) * (1.0 - tail)) - 1, n - 1)
                result.bounds[bucket][str(level)] = (
                    float(values[low_rank]),
                    float(values[high_rank]),
                )
        return result

    def apply(self, frame: pl.DataFrame, levels: Sequence[float] = LEVELS) -> pl.DataFrame:
        """Add ``low_<level>`` and ``high_<level>`` columns around ``pred``."""
        out = frame
        for level in levels:
            key = str(level)
            low = {b: v[key][0] for b, v in self.bounds.items()}
            high = {b: v[key][1] for b, v in self.bounds.items()}
            out = out.with_columns(
                (pl.col("pred") + pl.col("bucket").replace_strict(low, default=None)).alias(
                    f"low_{key}"
                ),
                (pl.col("pred") + pl.col("bucket").replace_strict(high, default=None)).alias(
                    f"high_{key}"
                ),
            )
        return out

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {"bounds": self.bounds, "counts": self.counts}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HorizonIntervals:
        """Rebuild from :meth:`to_dict`."""
        bounds = {
            b: {lv: (float(v[0]), float(v[1])) for lv, v in levels.items()}
            for b, levels in data["bounds"].items()
        }
        return cls(bounds=bounds, counts=dict(data["counts"]))


def grouped_folds(keys: Iterable[str], folds: int) -> list[list[str]]:
    """Deterministic folds: sorted keys dealt round-robin."""
    ordered = sorted(set(keys))
    if folds < 2 or folds > len(ordered):
        raise ValueError(f"need 2..{len(ordered)} folds, got {folds}")
    return [ordered[i::folds] for i in range(folds)]


def _fit(factory: ModelFactory, laps: pl.DataFrame) -> RelativeModel:
    model = factory()
    model.fit(laps)
    return model


def out_of_fold(
    factory: ModelFactory, laps: pl.DataFrame, folds: int, anchor_laps: int, by: str = "session_id"
) -> pl.DataFrame:
    """Forecasts of each fold from a model fitted on the other folds.

    Args:
        factory: Creates an unfitted model.
        laps: Prepared laps.
        folds: Number of folds.
        anchor_laps: Anchor laps per stint.
        by: Grouping column (whole values stay in one fold).

    Returns:
        Forecast frames of all folds, with a ``fold`` column.
    """
    parts = []
    for i, held in enumerate(grouped_folds(laps[by].to_list(), folds)):
        test = laps.filter(pl.col(by).is_in(held))
        model = _fit(factory, laps.filter(~pl.col(by).is_in(held)))
        parts.append(
            forecast(model, forecast_task(test, anchor_laps)).with_columns(fold=pl.lit(i))
        )
    return pl.concat(parts)


def evaluate_split(
    factory: ModelFactory,
    train: pl.DataFrame,
    test: pl.DataFrame,
    anchor_laps: int,
    inner_folds: int,
) -> pl.DataFrame:
    """Fit on ``train``, calibrate intervals by inner folds of ``train``, score ``test``.

    Returns:
        Forecasts of ``test`` with interval columns.
    """
    calibration = out_of_fold(factory, train, inner_folds, anchor_laps)
    intervals = HorizonIntervals.calibrate(calibration)
    model = _fit(factory, train)
    return intervals.apply(forecast(model, forecast_task(test, anchor_laps)))


def cross_validate(
    factory: ModelFactory,
    laps: pl.DataFrame,
    folds: int,
    inner_folds: int,
    anchor_laps: int,
    by: str = "session_id",
) -> pl.DataFrame:
    """Race- (or circuit-) grouped cross-validation with nested interval calibration."""
    parts = []
    for i, held in enumerate(grouped_folds(laps[by].to_list(), folds)):
        mask = pl.col(by).is_in(held)
        scored = evaluate_split(
            factory, laps.filter(~mask), laps.filter(mask), anchor_laps, inner_folds
        )
        parts.append(scored.with_columns(fold=pl.lit(i)))
    return pl.concat(parts)


def metrics(scored: pl.DataFrame, levels: Sequence[float] = LEVELS) -> pl.DataFrame:
    """Error and interval metrics per horizon bucket and overall.

    Columns: bucket, n, stints, mae, rmse, bias (mean error, actual - predicted),
    and per level coverage (share of laps inside the interval) and mean width.
    """
    interval_cols = [c for lv in levels for c in (f"low_{lv}", f"high_{lv}")]
    has_intervals = all(c in scored.columns for c in interval_cols)

    def summary(frame: pl.DataFrame) -> list[pl.Expr]:
        del frame
        exprs = [
            pl.len().alias("n"),
            pl.col("stint").n_unique().alias("stints"),
            pl.col("error").abs().mean().alias("mae"),
            (pl.col("error") ** 2).mean().sqrt().alias("rmse"),
            pl.col("error").mean().alias("bias"),
        ]
        if has_intervals:
            for lv in levels:
                inside = (pl.col("y") >= pl.col(f"low_{lv}")) & (
                    pl.col("y") <= pl.col(f"high_{lv}")
                )
                exprs.append(inside.mean().alias(f"coverage_{lv}"))
                exprs.append(
                    (pl.col(f"high_{lv}") - pl.col(f"low_{lv}")).mean().alias(f"width_{lv}")
                )
        return exprs

    by_bucket = scored.group_by("bucket").agg(summary(scored))
    overall = scored.select(summary(scored)).with_columns(bucket=pl.lit("all"))
    order = {b: i for i, b in enumerate((*BUCKETS, "all"))}
    return (
        pl.concat([by_bucket, overall.select(by_bucket.columns)])
        .with_columns(n=pl.col("n").cast(pl.Int64), stints=pl.col("stints").cast(pl.Int64))
        .sort(pl.col("bucket").replace_strict(order, return_dtype=pl.Int64))
    )


__all__ = [
    "BUCKETS",
    "HORIZON_EDGES",
    "LEVELS",
    "HorizonIntervals",
    "ModelFactory",
    "cross_validate",
    "evaluate_split",
    "forecast",
    "grouped_folds",
    "horizon_bucket",
    "metrics",
    "out_of_fold",
]
