"""Tyre models (M01): lap time within a race as a function of tyre age and context.

Each model learns ``m(x)``, a lap's time up to a constant per driver and race (the
driver-race "base pace" is not modelled here; M02 does that). Forecasts and tyre
deltas are differences of ``m``, so that constant cancels:

    lap time ≈ a[driver, race] + fuel_track·lap + offset[compound]
               + wear[compound](age) + temperature + traffic

Fuel burn and track evolution both change by one per lap and cannot be told apart
from race laps, so their sum is one term (``fuel_track``). Within a stint lap and
tyre age also rise together; the fit separates them because pit stops reset tyre
age while laps keep counting (estimates are within driver-race, not within stint).

Models:
    * ``flat``: no change (baseline B0).
    * ``global_linear``: fuel-and-track trend plus linear wear per compound, ordinary
      least squares (baseline B1, the Milestone 7 analysis).
    * ``circuit_linear``: adds (optionally curved) wear, warm-up of the first laps of
      a stint and of the race, track temperature and traffic, and
      circuit-specific wear, offsets and trend shrunk towards the global terms
      (ridge); Huber-weighted so slow laps from mistakes do not dominate.
    * ``circuit_boosted``: ``circuit_linear`` plus gradient-boosted trees on its
      within-race residuals.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

import numpy as np
import polars as pl
from numpy.typing import NDArray

from apex.models.tyre_data import DRY_COMPOUNDS

FloatArray = NDArray[np.float64]

AGE_SQUARED_SCALE = 100.0
WARMUP_STINT_LAPS = (1, 2, 3)
OPENING_LAPS = (2, 3)


class RelativeModel(Protocol):
    """A model of lap time up to a constant per driver and race."""

    name: str

    def fit(self, laps: pl.DataFrame) -> None:
        """Fit on prepared laps."""

    def relative(self, laps: pl.DataFrame) -> FloatArray:
        """``m(x)`` for each row (only differences within a driver-race are meaningful)."""


def _group_index(groups: pl.Series) -> tuple[NDArray[np.int64], int]:
    order = {value: i for i, value in enumerate(sorted(groups.unique().to_list()))}
    mapped = np.asarray([order[v] for v in groups.to_list()], dtype=np.int64)
    return mapped, len(order)


def _demean(
    x: FloatArray, y: FloatArray, groups: NDArray[np.int64], n_groups: int, w: FloatArray
) -> tuple[FloatArray, FloatArray]:
    weight = np.bincount(groups, weights=w, minlength=n_groups)
    weight[weight == 0] = 1.0
    mean_y = np.bincount(groups, weights=w * y, minlength=n_groups) / weight
    mean_x = (
        np.column_stack(
            [
                np.bincount(groups, weights=w * x[:, j], minlength=n_groups)
                for j in range(x.shape[1])
            ]
        )
        / weight[:, None]
    )
    return x - mean_x[groups], y - mean_y[groups]


def fit_within(
    x: FloatArray,
    y: FloatArray,
    groups: NDArray[np.int64],
    n_groups: int,
    penalty: FloatArray,
    huber_delta: float | None,
    iterations: int = 20,
) -> FloatArray:
    """Least squares within groups (fixed effects), ridge per column, optional Huber.

    Args:
        x: Design matrix.
        y: Response.
        groups: Group code per row (0..n_groups-1).
        n_groups: Number of groups.
        penalty: Ridge penalty per column (0 = unpenalised).
        huber_delta: Huber threshold in response units; ``None`` = least squares.
        iterations: Maximum reweighting iterations.

    Returns:
        Coefficients.
    """
    w = np.ones_like(y)
    beta = np.zeros(x.shape[1])
    for _ in range(iterations if huber_delta is not None else 1):
        xd, yd = _demean(x, y, groups, n_groups, w)
        xw = xd * w[:, None]
        lhs = xd.T @ xw + np.diag(penalty)
        new = np.linalg.solve(lhs, xw.T @ yd)
        converged = np.max(np.abs(new - beta)) < 1e-7
        beta = new
        if huber_delta is None or converged:
            break
        residual = np.abs(yd - xd @ beta)
        w = np.where(residual <= huber_delta, 1.0, huber_delta / np.maximum(residual, 1e-12))
    return beta


class FlatModel:
    """Baseline B0: lap time does not change."""

    name = "flat"

    def fit(self, laps: pl.DataFrame) -> None:
        """Nothing to learn."""

    def relative(self, laps: pl.DataFrame) -> FloatArray:
        """Zero for every lap."""
        return np.zeros(laps.height)

    def to_dict(self) -> dict[str, Any]:
        """Serialisable parameters."""
        return {"model": self.name}


@dataclass
class LinearModel:
    """Within-race linear lap-time model (baseline B1 or candidate C1).

    Attributes:
        name: ``global_linear`` or ``circuit_linear``.
        circuit_terms: Add circuit-specific wear, offsets and trend.
        extra_terms: Add warm-up, temperature and traffic terms.
        curvature: Add a squared tyre-age term per compound.
        ridge: Penalty on circuit-specific terms.
        huber_delta: Huber threshold (s); ``None`` = least squares.
    """

    name: str = "circuit_linear"
    circuit_terms: bool = True
    extra_terms: bool = True
    curvature: bool = True
    ridge: float = 1e4
    huber_delta: float | None = 1.0
    circuits: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    coef: list[float] = field(default_factory=list)

    def _design(self, laps: pl.DataFrame, circuits: Sequence[str]) -> tuple[FloatArray, list[str]]:
        compound = laps["compound"].to_numpy()
        age = laps["age"].to_numpy().astype(np.float64)
        lap = laps["lap"].to_numpy().astype(np.float64)
        cols: dict[str, FloatArray] = {"fuel_track": lap}
        for c in DRY_COMPOUNDS[1:]:
            cols[f"offset_{c}"] = (compound == c).astype(np.float64)
        for c in DRY_COMPOUNDS:
            cols[f"wear_{c}"] = age * (compound == c)
        if self.curvature:
            for c in DRY_COMPOUNDS:
                cols[f"wear2_{c}"] = age**2 / AGE_SQUARED_SCALE * (compound == c)
        if self.extra_terms:
            stint_lap = laps["stint_lap"].to_numpy()
            for n in WARMUP_STINT_LAPS:
                cols[f"warmup_{n}"] = (stint_lap == n).astype(np.float64)
            for n in OPENING_LAPS:
                cols[f"opening_lap_{n}"] = (lap == n).astype(np.float64)
            cols["track_temp"] = laps["track_temp_c"].to_numpy().astype(np.float64)
            for t in ("traffic_1s", "traffic_2s", "traffic_3s"):
                cols[t] = laps[t].to_numpy().astype(np.float64)
        if self.circuit_terms:
            circuit = laps["circuit_id"].to_numpy()
            for k in circuits:
                at = (circuit == k).astype(np.float64)
                cols[f"fuel_track:{k}"] = lap * at
                for c in DRY_COMPOUNDS[1:]:
                    cols[f"offset_{c}:{k}"] = cols[f"offset_{c}"] * at
                for c in DRY_COMPOUNDS:
                    cols[f"wear_{c}:{k}"] = cols[f"wear_{c}"] * at
        names = list(cols)
        return np.column_stack([cols[n] for n in names]), names

    def fit(self, laps: pl.DataFrame) -> None:
        """Fit within driver-race groups."""
        self.circuits = sorted(laps["circuit_id"].unique().to_list()) if self.circuit_terms else []
        x, names = self._design(laps, self.circuits)
        groups, n_groups = _group_index(laps["group"])
        penalty = np.array([self.ridge if ":" in n else 0.0 for n in names])
        # A tiny ridge keeps columns of absent compounds (all zero) solvable.
        penalty = penalty + 1e-6
        beta = fit_within(x, laps["y"].to_numpy(), groups, n_groups, penalty, self.huber_delta)
        self.columns = names
        self.coef = [float(b) for b in beta]

    def relative(self, laps: pl.DataFrame) -> FloatArray:
        """``m(x)``; circuits not seen in training use the global terms only."""
        x, names = self._design(laps, self.circuits)
        if names != self.columns:
            raise RuntimeError("design columns differ from the fitted model")
        return x @ np.asarray(self.coef)

    def coefficient(self, name: str) -> float:
        """A fitted coefficient by column name."""
        return self.coef[self.columns.index(name)]

    def to_dict(self) -> dict[str, Any]:
        """Serialisable parameters."""
        return {"model": "linear", **asdict(self)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LinearModel:
        """Rebuild from :meth:`to_dict`."""
        fields = {k: v for k, v in data.items() if k != "model"}
        return cls(**fields)


@dataclass
class BoostedModel:
    """Candidate C2: a linear model plus boosted trees on its within-race residuals."""

    base: LinearModel
    max_iter: int = 300
    learning_rate: float = 0.05
    max_depth: int = 4
    min_samples_leaf: int = 200
    seed: int = 7
    name: str = "circuit_boosted"
    circuits: list[str] = field(default_factory=list)
    booster: Any = None

    def _features(self, laps: pl.DataFrame) -> FloatArray:
        code = {k: float(i) for i, k in enumerate(self.circuits)}
        circuit = np.array([code.get(k, np.nan) for k in laps["circuit_id"].to_list()])
        compound = np.array([float(DRY_COMPOUNDS.index(c)) for c in laps["compound"].to_list()])
        return np.column_stack(
            [
                laps["age"].to_numpy().astype(np.float64),
                laps["stint_lap"].to_numpy().astype(np.float64),
                laps["lap"].to_numpy().astype(np.float64),
                laps["track_temp_c"].to_numpy().astype(np.float64),
                compound,
                circuit,
                laps["traffic_1s"].to_numpy().astype(np.float64),
                laps["traffic_2s"].to_numpy().astype(np.float64),
                laps["traffic_3s"].to_numpy().astype(np.float64),
            ]
        )

    def fit(self, laps: pl.DataFrame) -> None:
        """Fit the linear part, then trees on its within-race residuals."""
        from sklearn.ensemble import HistGradientBoostingRegressor

        self.base.fit(laps)
        relative = self.base.relative(laps)
        residual = laps["y"].to_numpy() - relative
        groups, n_groups = _group_index(laps["group"])
        counts = np.bincount(groups, minlength=n_groups)
        residual = (
            residual - (np.bincount(groups, weights=residual, minlength=n_groups) / counts)[groups]
        )
        self.circuits = sorted(laps["circuit_id"].unique().to_list())
        booster = HistGradientBoostingRegressor(
            loss="absolute_error",
            max_iter=self.max_iter,
            learning_rate=self.learning_rate,
            max_depth=self.max_depth,
            min_samples_leaf=self.min_samples_leaf,
            categorical_features=[4, 5],
            early_stopping=False,
            random_state=self.seed,
        )
        booster.fit(self._features(laps), residual)
        self.booster = booster

    def relative(self, laps: pl.DataFrame) -> FloatArray:
        """Linear ``m(x)`` plus the trees' correction."""
        correction = np.asarray(self.booster.predict(self._features(laps)), dtype=np.float64)
        return self.base.relative(laps) + correction


def model_from_spec(spec: Mapping[str, Any]) -> RelativeModel:
    """Create an unfitted model from a specification.

    Args:
        spec: ``{"model": "flat" | "global_linear" | "circuit_linear" |
            "circuit_boosted", ...parameters}``.

    Returns:
        The model.
    """
    kind = spec["model"]
    params = {k: v for k, v in spec.items() if k != "model"}
    if kind == "flat":
        return FlatModel()
    if kind == "global_linear":
        return LinearModel(
            name="global_linear",
            circuit_terms=False,
            extra_terms=False,
            curvature=False,
            huber_delta=None,
        )
    if kind == "circuit_linear":
        return LinearModel(name="circuit_linear", **params)
    if kind == "circuit_boosted":
        base_params = {
            k: params.pop(k) for k in ("ridge", "huber_delta", "curvature") if k in params
        }
        return BoostedModel(base=LinearModel(**base_params), **params)
    raise ValueError(f"unknown tyre model {kind!r}")


def spec_label(spec: Mapping[str, Any]) -> str:
    """Short readable label for a specification."""
    extra = ",".join(f"{k}={v}" for k, v in sorted(spec.items()) if k != "model")
    return f"{spec['model']}({extra})" if extra else str(spec["model"])


def canonical_sha256(value: Any) -> str:
    """SHA-256 of a value's canonical JSON."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


__all__ = [
    "BoostedModel",
    "FlatModel",
    "LinearModel",
    "RelativeModel",
    "canonical_sha256",
    "fit_within",
    "model_from_spec",
    "spec_label",
]
