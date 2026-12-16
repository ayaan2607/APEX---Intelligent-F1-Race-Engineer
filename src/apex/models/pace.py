"""Next-lap pace models (M02): baselines and candidates.

Every model predicts a lap's time from the car's earlier clean laps in the race and
the lap's as-of inputs (:mod:`apex.models.pace_data`):

* ``persistence`` (B0): median of the last 3 clean laps of the stint, or of the
  race on the first clean lap of a stint.
* ``tyre_persistence`` (B1): the same history, adjusted by the tyre model (M01)
  for the change in tyre age, fuel and track, warm-up, temperature and traffic
  between the history laps and this lap: ``reference + m(lap)``, where
  ``reference`` is the median of ``y - m`` over the history.
* ``linear`` (C1): B1 plus a Huber-fitted linear correction
  (:data:`apex.models.pace_data.CORRECTION_TERMS`): a race-wide history window,
  momentum from the previous lap, the first green lap after a neutralisation, the
  first laps of a stint and traffic.
* ``boosted`` (C2): C1 plus gradient-boosted trees on its residuals.

The tyre component is fitted on the same training races as the rest, so no part of
a model has seen the races it is scored on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl
from numpy.typing import NDArray

from apex.models.pace_data import correction_design, reference, with_history
from apex.models.tyre import LinearModel, model_from_spec
from apex.models.tyre_data import DRY_COMPOUNDS

FloatArray = NDArray[np.float64]

KINDS = ("persistence", "tyre_persistence", "linear", "boosted")
DEFAULT_TYRE_SPEC: dict[str, Any] = {"model": "circuit_linear", "ridge": 1e5, "curvature": True}
HUBER_DELTA_S = 1.0
HUBER_ITERATIONS = 20


def huber_lstsq(
    design: FloatArray, target: FloatArray, delta: float = HUBER_DELTA_S, iterations: int = 20
) -> FloatArray:
    """Huber regression by iteratively reweighted least squares."""
    weights = np.ones(target.size)
    coef = np.zeros(design.shape[1])
    for _ in range(iterations):
        root = np.sqrt(weights)
        coef = np.linalg.lstsq(design * root[:, None], target * root, rcond=None)[0]
        size = np.abs(target - design @ coef)
        weights = np.where(size <= delta, 1.0, delta / np.maximum(size, 1e-12))
    return np.asarray(coef, dtype=np.float64)


@dataclass
class NextLapModel:
    """A next-lap pace model (see the module docstring for the kinds).

    Attributes:
        kind: One of :data:`KINDS`.
        race_window: Clean laps in the race-wide history median.
        tyre_spec: Tyre model specification (a ``circuit_linear`` spec).
        seed: Seed of the boosted trees.
    """

    kind: str
    race_window: int = 3
    tyre_spec: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_TYRE_SPEC))
    seed: int = 7
    tyre: LinearModel | None = None
    coef: tuple[float, ...] = ()
    circuits: list[str] = field(default_factory=list)
    booster: Any = None

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in KINDS:
            raise ValueError(f"unknown pace model {self.kind!r}")

    @property
    def spec(self) -> dict[str, Any]:
        """The specification this model was built from."""
        spec: dict[str, Any] = {"model": self.kind}
        if self.kind != "persistence":
            spec["race_window"] = self.race_window
        return spec

    def prepare(self, laps: pl.DataFrame) -> pl.DataFrame:
        """Add the tyre value ``m``, ``r = y - m`` and the history columns.

        Rows without any earlier clean lap in the race cannot be predicted and are
        dropped.
        """
        if self.kind == "persistence":
            m = np.zeros(laps.height)
        else:
            if self.tyre is None:
                raise ValueError("the model is not fitted")
            m = self.tyre.relative(laps)
        frame = laps.with_columns(m=pl.Series(m)).with_columns(r=pl.col("y") - pl.col("m"))
        return with_history(frame, self.race_window).filter(pl.col("race_n") > 0)

    def _booster_features(self, prepared: pl.DataFrame) -> FloatArray:
        code = {k: float(i) for i, k in enumerate(self.circuits)}
        circuit = np.array([code.get(k, np.nan) for k in prepared["circuit_id"].to_list()])
        compound = np.array(
            [float(DRY_COMPOUNDS.index(c)) for c in prepared["compound"].to_list()]
        )
        spread = prepared["spread"].fill_null(np.nan).to_numpy().astype(np.float64)
        return np.column_stack(
            [
                compound,
                circuit,
                correction_design(prepared)[:, :-1],
                prepared["lap"].to_numpy().astype(np.float64),
                prepared["age"].to_numpy().astype(np.float64),
                prepared["stint_lap"].to_numpy().astype(np.float64),
                prepared["track_temp_c"].to_numpy().astype(np.float64),
                spread,
            ]
        )

    def fit(self, laps: pl.DataFrame) -> None:
        """Fit on prepared tyre laps (:func:`apex.models.pace_data.prepare_pace_laps`)."""
        if self.kind == "persistence":
            return
        tyre = model_from_spec(self.tyre_spec)
        if not isinstance(tyre, LinearModel):
            raise ValueError("the pace model needs a linear tyre model")
        tyre.fit(laps)
        self.tyre = tyre
        if self.kind == "tyre_persistence":
            return
        prepared = self.prepare(laps)
        target = prepared["r"].to_numpy() - reference(prepared)
        design = correction_design(prepared)
        self.coef = tuple(float(c) for c in huber_lstsq(design, target))
        if self.kind == "linear":
            return
        from sklearn.ensemble import HistGradientBoostingRegressor

        self.circuits = sorted(laps["circuit_id"].unique().to_list())
        residual = target - design @ np.asarray(self.coef)
        booster = HistGradientBoostingRegressor(
            loss="absolute_error",
            max_iter=300,
            learning_rate=0.05,
            max_depth=4,
            min_samples_leaf=200,
            categorical_features=[0, 1],
            early_stopping=False,
            random_state=self.seed,
        )
        booster.fit(self._booster_features(prepared), residual)
        self.booster = booster

    def predict(self, prepared: pl.DataFrame) -> FloatArray:
        """Predicted lap times (s) of rows from :meth:`prepare`."""
        if prepared.is_empty():  # early in a race no lap has an earlier clean one
            return np.empty(0, dtype=np.float64)
        if self.kind == "persistence":
            return np.asarray(prepared["b0"].to_numpy(), dtype=np.float64)
        level = reference(prepared) + prepared["m"].to_numpy()
        if self.kind == "tyre_persistence":
            return np.asarray(level, dtype=np.float64)
        pred = level + correction_design(prepared) @ np.asarray(self.coef)
        if self.kind == "boosted":
            pred = pred + self.booster.predict(self._booster_features(prepared))
        return np.asarray(pred, dtype=np.float64)

    def score(self, laps: pl.DataFrame) -> pl.DataFrame:
        """Prepared rows with ``pred`` and ``error`` (actual - predicted, s)."""
        prepared = self.prepare(laps)
        return prepared.with_columns(pred=pl.Series(self.predict(prepared))).with_columns(
            error=pl.col("y") - pl.col("pred")
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form (boosted trees are saved separately)."""
        return {
            "kind": self.kind,
            "race_window": self.race_window,
            "tyre_spec": self.tyre_spec,
            "seed": self.seed,
            "tyre": self.tyre.to_dict() if self.tyre is not None else None,
            "coef": list(self.coef),
            "circuits": self.circuits,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], booster: Any = None) -> NextLapModel:
        """Rebuild from :meth:`to_dict` (and the saved trees, if any)."""
        return cls(
            kind=str(data["kind"]),
            race_window=int(data["race_window"]),
            tyre_spec=dict(data["tyre_spec"]),
            seed=int(data["seed"]),
            tyre=LinearModel.from_dict(data["tyre"]) if data["tyre"] is not None else None,
            coef=tuple(float(c) for c in data["coef"]),
            circuits=list(data["circuits"]),
            booster=booster,
        )


def pace_model_from_spec(spec: Mapping[str, Any], seed: int = 7) -> NextLapModel:
    """Create an unfitted model from ``{"model": kind, "race_window": n}``."""
    params = {k: v for k, v in spec.items() if k != "model"}
    return NextLapModel(kind=str(spec["model"]), seed=seed, **params)


__all__ = [
    "DEFAULT_TYRE_SPEC",
    "KINDS",
    "NextLapModel",
    "huber_lstsq",
    "pace_model_from_spec",
]
