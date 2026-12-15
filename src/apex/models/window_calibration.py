"""Calibration of simulated undercut probabilities (decision W8).

With assumed plans the simulator's P(undercut succeeds) is too extreme and gives
the gap too little weight. The correction is a ridge logistic regression on the
log-odds of the simulated probability and the gap:

``P = sigmoid(a + b * logit(p) + c * gap_s)``

It is fitted on undercuts scored by a simulator that never saw their season.
``b`` must be positive, so that between two stop laps of one car (same gap) the one
the simulator prefers stays preferred.

Every training attempt stopped on the first candidate lap, the lap after the race
state. Applying the correction to later candidate laps is an extrapolation. There
are no labelled overcuts, so overcut probabilities are not corrected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.response import binary_report
from apex.models.safety_car import logistic_fit

TERMS = ("intercept", "logit_p", "gap_s")
CLIP = 0.005
"""Simulated probabilities are limited to [CLIP, 1 - CLIP]: 500 iterations
cannot tell smaller chances from 0."""


def _design(p: np.ndarray, gap_s: np.ndarray) -> np.ndarray:
    clipped = np.clip(p, CLIP, 1.0 - CLIP)
    return np.column_stack([np.ones(p.size), np.log(clipped / (1.0 - clipped)), gap_s])


def _columns(scored: pl.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    p, gap, y = (
        scored[c].cast(pl.Float64).to_numpy() for c in ("p_predicted", "gap_s", "success")
    )
    return p, gap, y


@dataclass
class WindowCalibration:
    """Maps a simulated undercut probability and the gap to a corrected probability.

    Attributes:
        l2: Ridge penalty on the slope and gap terms.
        coef: Coefficients in the order of :data:`TERMS`; empty before fitting.
        seasons: Seasons of the attempts it was fitted on.
    """

    l2: float = 1.0
    coef: list[float] = field(default_factory=list)
    seasons: tuple[int, ...] = ()

    def fit(self, scored: pl.DataFrame) -> WindowCalibration:
        """Fit on scored attempts (``p_predicted``, ``gap_s``, ``success``, ``season``)."""
        if scored.is_empty():
            raise ValueError("no scored attempts to calibrate on")
        p, gap, y = _columns(scored)
        coef = logistic_fit(_design(p, gap), y, np.zeros(y.size), self.l2)
        if coef[1] <= 0:
            raise ValueError(
                f"simulated probabilities do not rank the outcomes (slope {coef[1]:.3f})"
            )
        self.coef = [float(c) for c in coef]
        self.seasons = tuple(sorted(int(s) for s in scored["season"].unique().to_list()))
        return self

    def apply(self, p: np.ndarray, gap_s: np.ndarray) -> np.ndarray:
        """Corrected probabilities."""
        if not self.coef:
            raise ValueError("the calibration is not fitted")
        x = _design(np.asarray(p, dtype=float), np.asarray(gap_s, dtype=float))
        return np.asarray(1.0 / (1.0 + np.exp(-(x @ np.asarray(self.coef)))), dtype=np.float64)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready parameters."""
        return {
            "terms": list(TERMS),
            "clip": CLIP,
            "l2": self.l2,
            "coef": self.coef,
            "seasons": list(self.seasons),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WindowCalibration:
        """Inverse of :meth:`to_dict`."""
        if list(data["terms"]) != list(TERMS) or float(data["clip"]) != CLIP:
            raise ValueError("the stored calibration uses other terms")
        return cls(
            l2=float(data["l2"]),
            coef=[float(c) for c in data["coef"]],
            seasons=tuple(int(s) for s in data["seasons"]),
        )


def evaluate_calibration(scored: pl.DataFrame, l2: float = 1.0) -> dict[str, Any]:
    """Leave-one-season-out test of the correction against its alternatives.

    For each season the correction, the gap-only logistic and the historical rate
    are fitted on the other seasons. ``pooled`` joins every held-out prediction.
    """
    seasons = sorted(int(s) for s in scored["season"].unique().to_list())
    if len(seasons) < 2:
        raise ValueError("the evaluation needs at least two seasons")
    held: dict[str, list[np.ndarray]] = {}
    outcomes = []
    by_season: dict[str, Any] = {}
    for season in seasons:
        train = scored.filter(pl.col("season") != season)
        p, gap, y = _columns(scored.filter(pl.col("season") == season))
        _, train_gap, train_y = _columns(train)
        x = np.column_stack([np.ones(train_gap.size), train_gap])
        coef = logistic_fit(x, train_y, np.zeros(train_y.size), l2)
        predictions = {
            "raw": p,
            "calibrated": WindowCalibration(l2).fit(train).apply(p, gap),
            "gap_logistic": np.asarray(1.0 / (1.0 + np.exp(-(coef[0] + coef[1] * gap)))),
            "rate": np.full(y.size, train_y.mean()),
        }
        by_season[str(season)] = {k: binary_report(y, v) for k, v in predictions.items()}
        outcomes.append(y)
        for name, values in predictions.items():
            held.setdefault(name, []).append(values)
    joined = np.concatenate(outcomes)
    pooled = {k: binary_report(joined, np.concatenate(v)) for k, v in held.items()}
    return {"pooled": pooled, "seasons": by_season}


__all__ = ["CLIP", "TERMS", "WindowCalibration", "evaluate_calibration"]
