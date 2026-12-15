"""Predictive distributions from normalised conformal quantiles, and calibration metrics.

A point model gives ``pred``; a scale model gives ``s > 0`` from known inputs
(``log |error|`` regressed on a design matrix). The standardised errors
``z = (y - pred) / s`` of races outside the fitted model's training data give
empirical quantiles ``z_q``, and the predictive ``q``-quantile of a new lap is
``pred + s * z_q``. With exchangeable races the marginal coverage holds in finite
samples (split conformal); the scale model makes the width depend on the lap.

Calibration is judged on races used for neither fitting nor calibration: for each
level ``q``, the share of actual values at or below the predicted ``q``-quantile
should be ``q``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]

LEVELS: tuple[float, ...] = (
    0.025,
    0.05,
    0.1,
    0.15,
    0.2,
    0.25,
    0.3,
    0.35,
    0.4,
    0.45,
    0.5,
    0.55,
    0.6,
    0.65,
    0.7,
    0.75,
    0.8,
    0.85,
    0.9,
    0.95,
    0.975,
)
CENTRAL = {0.8: (0.1, 0.9), 0.95: (0.025, 0.975)}
ABS_ERROR_FLOOR = 0.001  # timing resolution (1 ms); keeps log|error| finite


def quantile_column(level: float) -> str:
    """Column holding the predictive ``level``-quantile."""
    return f"q_{level:g}"


def conformal_quantile(values: FloatArray, level: float) -> float:
    """Finite-sample ``level``-quantile of ``values`` (rank ``ceil((n+1)q)``).

    Below the median the lower rank ``floor((n+1)q)`` is used, so the two tails
    are treated symmetrically.
    """
    ordered = np.sort(values)
    n = ordered.size
    if n == 0:
        raise ValueError("no values to take a quantile of")
    if level >= 0.5:
        rank = min(math.ceil((n + 1) * level), n) - 1
    else:
        rank = max(math.floor((n + 1) * level), 1) - 1
    return float(ordered[rank])


@dataclass
class NormalisedQuantiles:
    """Scale model and standardised-error quantiles.

    Attributes:
        scale_coef: Coefficients of ``log s`` on the scale design.
        z: ``{level: quantile of standardised errors}``.
        count: Calibration rows.
    """

    scale_coef: tuple[float, ...] = ()
    z: dict[float, float] = field(default_factory=dict)
    count: int = 0

    def scale(self, design: FloatArray) -> FloatArray:
        """Predicted scale ``s`` of each row."""
        return np.asarray(np.exp(design @ np.asarray(self.scale_coef)), dtype=np.float64)

    @classmethod
    def calibrate(
        cls,
        errors: FloatArray,
        design: FloatArray,
        levels: Sequence[float] = LEVELS,
    ) -> NormalisedQuantiles:
        """Fit the scale model and the quantiles on out-of-sample errors.

        The scale model and the quantiles use the same rows; the scale model has a
        handful of coefficients, so the effect on coverage is small, and it is
        measured on separate races in every evaluation.
        """
        if errors.size == 0:
            raise ValueError("no errors to calibrate on")
        target = np.log(np.abs(errors) + ABS_ERROR_FLOOR)
        coef = np.linalg.lstsq(design, target, rcond=None)[0]
        result = cls(scale_coef=tuple(float(c) for c in coef), count=int(errors.size))
        z = errors / result.scale(design)
        result.z = {float(lv): conformal_quantile(z, lv) for lv in levels}
        return result

    def apply(self, frame: pl.DataFrame, design: FloatArray) -> pl.DataFrame:
        """Add ``scale`` and one quantile column per level around ``pred``."""
        s = self.scale(design)
        pred = frame["pred"].to_numpy()
        return frame.with_columns(
            pl.Series("scale", s),
            *(pl.Series(quantile_column(lv), pred + s * zq) for lv, zq in self.z.items()),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "scale_coef": list(self.scale_coef),
            "z": {str(k): v for k, v in self.z.items()},
            "count": self.count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NormalisedQuantiles:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            scale_coef=tuple(float(c) for c in data["scale_coef"]),
            z={float(k): float(v) for k, v in data["z"].items()},
            count=int(data["count"]),
        )


def _accuracy() -> list[pl.Expr]:
    return [
        pl.len().alias("n"),
        pl.col("error").abs().mean().alias("mae"),
        (pl.col("error") ** 2).mean().sqrt().alias("rmse"),
        pl.col("error").mean().alias("bias"),
    ]


def _calibration(levels: Sequence[float]) -> list[pl.Expr]:
    exprs: list[pl.Expr] = []
    below = [(pl.col("y") <= pl.col(quantile_column(lv))).mean() for lv in levels]
    exprs.append(
        pl.mean_horizontal([(b - lv).abs() for b, lv in zip(below, levels, strict=True)]).alias(
            "calibration_error"
        )
    )
    pinball = [
        pl.when(pl.col("y") >= pl.col(quantile_column(lv)))
        .then(lv * (pl.col("y") - pl.col(quantile_column(lv))))
        .otherwise((1 - lv) * (pl.col(quantile_column(lv)) - pl.col("y")))
        .mean()
        for lv in levels
    ]
    exprs.append(pl.mean_horizontal(pinball).alias("quantile_score"))
    for nominal, (low, high) in CENTRAL.items():
        lo, hi = pl.col(quantile_column(low)), pl.col(quantile_column(high))
        exprs.append(
            ((pl.col("y") >= lo) & (pl.col("y") <= hi)).mean().alias(f"coverage_{nominal}")
        )
        exprs.append((hi - lo).mean().alias(f"width_{nominal}"))
    return exprs


def has_quantiles(frame: pl.DataFrame, levels: Sequence[float] = LEVELS) -> bool:
    """Whether ``frame`` carries every quantile column."""
    return all(quantile_column(lv) in frame.columns for lv in levels)


def calibration_metrics(
    scored: pl.DataFrame,
    groups: Mapping[str, pl.Expr],
    levels: Sequence[float] = LEVELS,
) -> pl.DataFrame:
    """Accuracy and calibration overall and per subgroup.

    Args:
        scored: Rows with ``y``, ``pred``, ``error`` and, optionally, the quantile
            columns of ``levels``.
        groups: Subgroup name → row filter (``all`` is added first).
        levels: Quantile levels.

    Returns:
        One row per group: ``group``, ``n``, ``mae``, ``rmse``, ``bias`` (actual -
        predicted) and, with quantiles, ``calibration_error`` (mean absolute gap
        between the share below each predicted quantile and its level),
        ``quantile_score`` (mean pinball loss over the levels; twice it
        approximates the CRPS), and 80 % and 95 % central coverage and width.
    """
    with_quantiles = has_quantiles(scored, levels)
    exprs = _accuracy() + (_calibration(levels) if with_quantiles else [])
    rows = []
    for name, condition in {"all": pl.lit(True), **groups}.items():
        subset = scored.filter(condition)
        if subset.height == 0:
            continue
        rows.append(subset.select(exprs).with_columns(group=pl.lit(name)))
    frame = pl.concat(rows, how="diagonal")
    return frame.select("group", *(c for c in frame.columns if c != "group")).with_columns(
        n=pl.col("n").cast(pl.Int64)
    )


def reliability(scored: pl.DataFrame, levels: Sequence[float] = LEVELS) -> list[dict[str, float]]:
    """The calibration curve: observed share at or below each predicted quantile."""
    return [
        {
            "level": float(lv),
            "observed": float(np.mean((scored["y"] <= scored[quantile_column(lv)]).to_numpy())),
        }
        for lv in levels
    ]


__all__ = [
    "CENTRAL",
    "LEVELS",
    "NormalisedQuantiles",
    "calibration_metrics",
    "conformal_quantile",
    "has_quantiles",
    "quantile_column",
    "reliability",
]
