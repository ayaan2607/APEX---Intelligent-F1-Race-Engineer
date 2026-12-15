"""Current race pace and tyre curves for mid-race simulation (decision W2).

M02 corrects each clean lap for tyres, fuel, track and traffic with its embedded
M01 tyre component ``m`` (a ``circuit_linear`` tyre model fitted with it):
``r = y - m``. A car's current pace is the median ``r`` of its last clean laps,
and a future lap is predicted as ``pace + m(compound, age, lap)``. Using the same
``m`` for both keeps pace and tyre curve consistent.

:class:`RacePace` is built from the registered pace model
(:meth:`RacePace.from_predictor`) or fitted on chosen seasons
(:meth:`RacePace.fit`), so backtests can leave the test season out.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl

from apex.models.pace import DEFAULT_TYRE_SPEC
from apex.models.pace_training import PacePredictor
from apex.models.tyre import LinearModel, model_from_spec
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.models.tyre_training import REFERENCE_LAP, SETTLED_STINT_LAP

Z80 = 1.2816
MAX_AGE = 70
FUTURE_LAPS = 10
"""Horizon over which a car's pace estimate is judged (laps)."""
WINDOWS = (3, 5, 8, 12, 20)
"""Candidate numbers of recent clean laps in the pace median."""
FIRST_ORIGIN, ORIGIN_STEP = 10, 5
"""Race laps at which pace estimates are judged."""
MIN_FIELD = 8
"""Cars needed at an origin to measure the field-wide part of the error."""


def _robust_sd(values: np.ndarray) -> float:
    return float(1.4826 * np.median(np.abs(values - np.median(values)))) if values.size else 0.0


def split_spread(errors: pl.DataFrame) -> tuple[float, float]:
    """Per-car and field-wide robust spreads of pace errors (see :meth:`RacePace.fit`)."""
    grouped = errors.with_columns(
        common=pl.col("error").median().over("session_id", "origin"),
        cars=pl.len().over("session_id", "origin"),
    ).filter(pl.col("cars") >= MIN_FIELD)
    if grouped.is_empty():
        return (_robust_sd(errors["error"].to_numpy()) if errors.height else 0.4), 0.0
    individual = _robust_sd((grouped["error"] - grouped["common"]).to_numpy())
    common = _robust_sd(grouped.unique(["session_id", "origin"])["common"].to_numpy())
    return individual, common


@dataclass
class CarPace:
    """One car's current corrected pace (s) and the clean laps it rests on."""

    pace_s: float
    laps: int


@dataclass
class RacePace:
    """Tyre curve and current-pace estimator (see the module docstring).

    Attributes:
        tyre: The linear tyre component ``m``.
        race_window: Clean laps in the pace median.
        pace_sd_s: Standard deviation of a car's mean corrected pace over the next
            :data:`FUTURE_LAPS` laps around the estimate.
        source: Where the components came from.
    """

    tyre: LinearModel
    race_window: int
    pace_sd_s: float
    source: dict[str, Any]

    @classmethod
    def from_predictor(cls, predictor: PacePredictor) -> RacePace:
        """From a registered M02 model (its tyre component and advantage bounds)."""
        model = predictor.calibrated.model
        if model.tyre is None:
            raise ValueError("the pace model has no tyre component")
        low, high = predictor.advantage.bounds.get(0.8, (-0.6, 0.6))
        # The advantage compares two cars; one car's share of its spread.
        sd = (high - low) / (2 * Z80) / np.sqrt(2.0)
        return cls(
            model.tyre,
            model.race_window,
            float(sd),
            {"pace_model": predictor.version, "trained_on": predictor.trained_on},
        )

    @classmethod
    def fit(
        cls,
        laps: pl.DataFrame,
        tyre_spec: Mapping[str, Any] = DEFAULT_TYRE_SPEC,
        windows: Sequence[int] = WINDOWS,
    ) -> RacePace:
        """Fit the tyre component, choose the pace window and measure the spread.

        The window is the number of recent clean laps whose median ``r`` best
        predicts the mean ``r`` of the next :data:`FUTURE_LAPS` laps (mean absolute
        error over the training laps). The spread is the per-car part of that
        error: the part shared by the field at the same point of a race (track
        evolution the tyre curve misses) moves every car alike and does not
        change the order, so it is measured (``common_sd_s``) but not drawn.
        """
        tyre = model_from_spec(tyre_spec)
        if not isinstance(tyre, LinearModel):
            raise ValueError("a linear tyre specification is needed")
        tyre.fit(laps)
        out = cls(tyre, windows[0], 0.0, {"seasons": sorted(laps["season"].unique().to_list())})
        frame = out.residuals(laps)
        scores = {k: out.errors(frame, k) for k in windows}
        mae = {
            k: float(np.mean(np.abs(v["error"].to_numpy()))) if v.height else np.inf
            for k, v in scores.items()
        }
        out.race_window = min(windows, key=lambda k: mae[k])
        individual, common = split_spread(scores[out.race_window])
        out.pace_sd_s = individual
        out.source["window_mae"] = {str(k): round(v, 4) for k, v in mae.items()}
        out.source["common_sd_s"] = round(common, 4)
        return out

    def residuals(self, laps: pl.DataFrame) -> pl.DataFrame:
        """``laps`` with ``r = y - m``."""
        return laps.with_columns(r=pl.Series(laps["y"].to_numpy() - self.tyre.relative(laps)))

    def errors(self, frame: pl.DataFrame, window: int) -> pl.DataFrame:
        """Mean ``r`` of the next laps minus the median of the last ``window`` laps.

        Origins every :data:`ORIGIN_STEP` race laps from lap :data:`FIRST_ORIGIN`;
        a car needs 3 clean laps before and 5 in the next :data:`FUTURE_LAPS` laps.
        Returns ``session_id, origin, error``.
        """
        rows: list[tuple[str, int, float]] = []
        for (session, _), car in frame.sort("lap").group_by("session_id", "driver_id"):
            lap = car["lap"].to_numpy()
            r = car["r"].to_numpy()
            for origin in range(FIRST_ORIGIN, int(lap.max()), ORIGIN_STEP):
                past = r[lap < origin][-window:]
                future = r[(lap >= origin) & (lap < origin + FUTURE_LAPS)]
                if past.size >= 3 and future.size >= 5:
                    rows.append((str(session), origin, float(future.mean() - np.median(past))))
        return pl.DataFrame(
            rows,
            schema={"session_id": pl.String, "origin": pl.Int64, "error": pl.Float64},
            orient="row",
        )

    def current(self, laps: pl.DataFrame) -> dict[str, CarPace]:
        """Each car's pace from its clean laps in ``laps`` (one race, laps so far)."""
        if laps.is_empty():
            return {}
        frame = self.residuals(laps).sort("driver_id", "lap")
        out = {}
        for (driver,), car in frame.group_by("driver_id"):
            r = car["r"].to_numpy()
            out[str(driver)] = CarPace(float(np.median(r[-self.race_window :])), int(r.size))
        return out

    def _rows(
        self,
        circuit_id: str,
        compound: str,
        ages: Sequence[float],
        laps: Sequence[int],
        temp: float,
    ) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "circuit_id": [circuit_id] * len(ages),
                "compound": [compound] * len(ages),
                "lap": [int(x) for x in laps],
                "age": [float(a) for a in ages],
                "stint_lap": [SETTLED_STINT_LAP] * len(ages),
                "track_temp_c": [float(temp)] * len(ages),
                "traffic_1s": [False] * len(ages),
                "traffic_2s": [False] * len(ages),
                "traffic_3s": [False] * len(ages),
            }
        )

    def tyre_table(
        self, circuit_id: str, track_temp_c: float, max_age: int = MAX_AGE
    ) -> dict[str, tuple[float, ...]]:
        """``m`` per dry compound for tyre ages 0..max_age at the reference lap."""
        ages = list(range(max_age + 1))
        table = {}
        for compound in DRY_COMPOUNDS:
            frame = self._rows(
                circuit_id, compound, ages, [REFERENCE_LAP] * len(ages), track_temp_c
            )
            table[compound] = tuple(float(v) for v in self.tyre.relative(frame))
        return table

    def fuel_per_lap(self, circuit_id: str, track_temp_c: float) -> float:
        """Change of ``m`` per race lap with the tyres held (fuel burn and track)."""
        laps = [REFERENCE_LAP, REFERENCE_LAP + 10]
        frame = self._rows(circuit_id, "medium", [10.0, 10.0], laps, track_temp_c)
        values = self.tyre.relative(frame)
        return float((values[1] - values[0]) / 10.0)


__all__ = ["CarPace", "RacePace", "split_spread"]
