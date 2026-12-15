"""Rival-response model: does the car ahead cover an undercut? (decision W4).

Target: the defender of an undercut attempt (:mod:`apex.models.undercut_data`)
pits on the lap after the attacker. Everything the model sees was known when the
attacker pitted: the gap, both tyre ages, the defender's compound and stops, and
the share of the race left.

Candidates:

* ``rate``: the historical response rate (the baseline).
* ``logistic``: a ridge logistic regression on :data:`TERMS`.

Validation is race-grouped cross-validation on the selection seasons and a
forward test on later seasons (no attempt of a test race is used in fitting).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.safety_car import logistic_fit, probability_metrics, reliability_bins
from apex.models.validation import grouped_folds

KINDS = ("rate", "logistic")
TERMS = (
    "intercept",
    "gap_s",
    "defender_age",
    "attacker_age",
    "laps_left_fraction",
    "defender_soft",
    "defender_hard",
    "defender_stopped",
)
EPS = 1e-6


def calibration_error(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    """Expected calibration error over equal-count bins of the predictions."""
    if y.size == 0:
        return float("nan")
    rows = reliability_bins(y, p, min(bins, y.size))
    return float(sum(r["n"] * abs(r["mean_prediction"] - r["observed"]) for r in rows) / y.size)


def calibration_floor(p: np.ndarray, bins: int = 10, draws: int = 400, seed: int = 7) -> float:
    """Median ECE of a perfectly calibrated model with these predictions.

    Outcomes are drawn as Bernoulli(p); the result is the calibration error that
    sampling noise alone produces at this sample size.
    """
    if p.size == 0:
        return float("nan")
    rng = np.random.default_rng(seed)
    values = [
        calibration_error((rng.random(p.size) < p).astype(float), p, bins) for _ in range(draws)
    ]
    return float(np.median(values))


def binary_report(y: np.ndarray, p: np.ndarray, bins: int = 10) -> dict[str, Any]:
    """Log loss, Brier score, calibration error and reliability bins."""
    out: dict[str, Any] = probability_metrics(y, p)
    out["ece"] = round(calibration_error(y, p, bins), 5)
    out["ece_floor"] = round(calibration_floor(p, bins), 5)
    out["reliability"] = reliability_bins(y, p, min(bins, max(1, y.size)))
    return out


def design(rows: pl.DataFrame) -> np.ndarray:
    """Design matrix in :data:`TERMS` order."""
    compound = rows["defender_compound"].to_numpy()
    return np.column_stack(
        [
            np.ones(rows.height),
            rows["gap_s"].to_numpy().astype(float),
            rows["defender_age"].fill_null(15).to_numpy().astype(float),
            rows["attacker_age"].fill_null(15).to_numpy().astype(float),
            rows["laps_left_fraction"].to_numpy().astype(float),
            (compound == "soft").astype(float),
            (compound == "hard").astype(float),
            (rows["defender_stops"].fill_null(0).to_numpy() > 0).astype(float),
        ]
    )


@dataclass
class ResponseModel:
    """P(the defender pits on the next lap) for an undercut attempt.

    Attributes:
        kind: ``rate`` or ``logistic``.
        l2: Ridge penalty on the standardised logistic terms.
    """

    kind: str = "logistic"
    l2: float = 1.0
    rate: float = 0.0
    coef: list[float] = field(default_factory=list)
    mean: list[float] = field(default_factory=list)
    scale: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in KINDS:
            raise ValueError(f"unknown response model {self.kind!r}")

    def fit(self, rows: pl.DataFrame) -> ResponseModel:
        """Fit on attempts with a ``response`` label."""
        y = rows["response"].to_numpy().astype(float)
        if y.size == 0:
            raise ValueError("no attempts to fit")
        self.rate = float(np.clip(y.mean(), EPS, 1 - EPS))
        if self.kind == "logistic":
            x = design(rows)
            mean, scale = x.mean(axis=0), x.std(axis=0)
            mean[0], scale[0] = 0.0, 1.0
            scale[scale == 0] = 1.0
            self.mean, self.scale = mean.tolist(), scale.tolist()
            z = (x - mean) / scale
            self.coef = logistic_fit(z, y, np.zeros(y.size), self.l2).tolist()
        return self

    def predict(self, rows: pl.DataFrame) -> np.ndarray:
        """Response probability per attempt."""
        if self.kind == "rate" or not self.coef:
            return np.full(rows.height, self.rate)
        z = (design(rows) - np.asarray(self.mean)) / np.asarray(self.scale)
        return np.asarray(1.0 / (1.0 + np.exp(-(z @ np.asarray(self.coef)))), dtype=np.float64)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready parameters."""
        return {
            "kind": self.kind,
            "l2": self.l2,
            "rate": self.rate,
            "terms": list(TERMS),
            "coef": self.coef,
            "mean": self.mean,
            "scale": self.scale,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResponseModel:
        """Inverse of :meth:`to_dict`."""
        if data.get("coef") and list(data["terms"]) != list(TERMS):
            raise ValueError("the stored model uses other terms")
        return cls(
            kind=data["kind"],
            l2=float(data["l2"]),
            rate=float(data["rate"]),
            coef=list(data["coef"]),
            mean=list(data["mean"]),
            scale=list(data["scale"]),
        )


def response_rows(attempts: pl.DataFrame) -> pl.DataFrame:
    """Attempts usable for the response model: green on the attacker's lap and the next."""
    return attempts.filter(pl.col("green_response") & pl.col("gap_s").is_not_null())


def evaluate_response(
    rows: pl.DataFrame, selection: Sequence[str], test: Sequence[str], folds: int = 5
) -> dict[str, Any]:
    """Grouped CV on ``selection`` events, forward test on ``test`` events."""
    train = rows.filter(pl.col("event_id").is_in(list(selection)))
    held = rows.filter(pl.col("event_id").is_in(list(test)))
    cv: dict[str, Any] = {}
    forward: dict[str, Any] = {}
    for kind in KINDS:
        y_all, p_all = [], []
        for fold in grouped_folds(train["event_id"].to_list(), folds):
            fit = train.filter(~pl.col("event_id").is_in(fold))
            score = train.filter(pl.col("event_id").is_in(fold))
            p_all.append(ResponseModel(kind).fit(fit).predict(score))
            y_all.append(score["response"].to_numpy().astype(float))
        cv[kind] = binary_report(np.concatenate(y_all), np.concatenate(p_all))
        if held.height:
            p = ResponseModel(kind).fit(train).predict(held)
            forward[kind] = binary_report(held["response"].to_numpy().astype(float), p)
    chosen = min(KINDS, key=lambda k: (cv[k]["log_loss"], k != "rate"))
    return {"cv": cv, "forward": forward, "chosen": chosen}


__all__ = [
    "KINDS",
    "TERMS",
    "ResponseModel",
    "binary_report",
    "calibration_error",
    "calibration_floor",
    "design",
    "evaluate_response",
    "response_rows",
]
