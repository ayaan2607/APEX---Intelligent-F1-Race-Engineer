"""Short-range weather and track conditions (auxiliary model for the simulator).

From the circuit's own weather station (one sample a minute), forecast at
horizons of :data:`HORIZONS` minutes (decision A4):

* track temperature: ``persistence`` (the baseline) and ``trend`` (per horizon,
  ``T + a + b * (T - T_10min_ago) + c * (T - air)``, least squares), with empirical
  residual intervals per horizon;
* rain at the station: ``climatology`` (the circuit's shrunk share of rainy
  samples), ``markov`` (share raining ``h`` minutes later given raining now or not)
  and ``logistic`` (raining now, rain in the last 10 minutes, humidity, pressure
  change over 10 minutes).

Without a forecast source, rain that has not started near the circuit is close to
unpredictable from station data; the onset subgroup measures exactly that.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.calibration import conformal_quantile
from apex.models.protocols import WeatherForecast, WeatherQuery
from apex.models.safety_car import logistic_fit, probability_metrics

HORIZONS = (5, 10, 20, 30)
LOOKBACK_MIN = 10
MATCH_TOLERANCE_S = 45
LEVELS = (0.8, 0.95)
RAIN_TERMS = ("constant", "rain_now", "rain_recent", "humidity", "pressure_change")
CLIMATE_PRIOR = 200.0


def weather_origins(weather: pl.DataFrame, horizons: Sequence[int] = HORIZONS) -> pl.DataFrame:
    """Forecast origins: every sample with its inputs and the value ``h`` minutes later.

    Inputs come from the sample itself and the one :data:`LOOKBACK_MIN` minutes
    earlier; targets from the sample nearest ``h`` minutes later (within
    :data:`MATCH_TOLERANCE_S`). Origins without a target are dropped.

    Returns:
        One row per origin and horizon: ``session_id, circuit_id, season, time_utc,
        horizon, track_temp_c, air_temp_c, humidity_pct, rain_now, rain_recent,
        temp_change, pressure_change, target_temp, target_rain``.
    """
    base = weather.sort("session_id", "time_utc").select(
        "session_id",
        "circuit_id",
        "season",
        "time_utc",
        "track_temp_c",
        "air_temp_c",
        "humidity_pct",
        "pressure_mbar",
        pl.col("rainfall").fill_null(False).alias("rain_now"),
    )
    tolerance = f"{MATCH_TOLERANCE_S}s"
    lookback = base.select(
        "session_id",
        (pl.col("time_utc") + pl.duration(minutes=LOOKBACK_MIN)).alias("time_utc"),
        pl.col("track_temp_c").alias("temp_before"),
        pl.col("pressure_mbar").alias("pressure_before"),
    ).sort("time_utc")
    recent = base.with_columns(
        rain_recent=pl.col("rain_now")
        .cast(pl.Int8)
        .rolling_max_by("time_utc", window_size=f"{LOOKBACK_MIN}m")
        .over("session_id")
        .cast(pl.Boolean)
    )
    origins = recent.sort("time_utc").join_asof(
        lookback,
        on="time_utc",
        by="session_id",
        strategy="nearest",
        tolerance=tolerance,
        check_sortedness=False,
    )
    parts = []
    for horizon in horizons:
        future = base.select(
            "session_id",
            (pl.col("time_utc") - pl.duration(minutes=horizon)).alias("time_utc"),
            pl.col("track_temp_c").alias("target_temp"),
            pl.col("rain_now").alias("target_rain"),
        ).sort("time_utc")
        joined = origins.join_asof(
            future,
            on="time_utc",
            by="session_id",
            strategy="nearest",
            tolerance=tolerance,
            check_sortedness=False,
        ).with_columns(horizon=pl.lit(horizon, pl.Int64))
        parts.append(joined.filter(pl.col("target_temp").is_not_null()))
    return (
        pl.concat(parts)
        .with_columns(
            temp_change=(pl.col("track_temp_c") - pl.col("temp_before")).fill_null(0.0),
            pressure_change=(pl.col("pressure_mbar") - pl.col("pressure_before")).fill_null(0.0),
            rain_recent=pl.col("rain_recent") & ~pl.col("rain_now"),
        )
        .select(
            "session_id",
            "circuit_id",
            "season",
            "time_utc",
            "horizon",
            "track_temp_c",
            "air_temp_c",
            "humidity_pct",
            "rain_now",
            "rain_recent",
            "temp_change",
            "pressure_change",
            "target_temp",
            "target_rain",
        )
        .sort("session_id", "time_utc", "horizon")
    )


def _temp_design(rows: pl.DataFrame) -> np.ndarray:
    return np.column_stack(
        [
            np.ones(rows.height),
            rows["temp_change"].to_numpy().astype(float),
            (rows["track_temp_c"] - rows["air_temp_c"]).to_numpy().astype(float),
        ]
    )


def _rain_design(rows: pl.DataFrame) -> np.ndarray:
    return np.column_stack(
        [
            np.ones(rows.height),
            rows["rain_now"].to_numpy().astype(float),
            rows["rain_recent"].to_numpy().astype(float),
            rows["humidity_pct"].to_numpy().astype(float) / 100.0,
            rows["pressure_change"].to_numpy().astype(float),
        ]
    )


@dataclass
class WeatherModel:
    """Track-temperature and rain forecasts per horizon.

    Attributes:
        temp_kind: ``persistence`` or ``trend``.
        rain_kind: ``climatology``, ``markov`` or ``logistic``.
        l2: Ridge penalty of the rain logistic.
    """

    temp_kind: str = "trend"
    rain_kind: str = "logistic"
    l2: float = 1.0
    temp_coef: dict[str, list[float]] = field(default_factory=dict)
    temp_bounds: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)
    rain_coef: dict[str, list[float]] = field(default_factory=dict)
    climate: dict[str, float] = field(default_factory=dict)
    climate_global: float = 0.0

    def __post_init__(self) -> None:
        """Reject unknown kinds."""
        if self.temp_kind not in ("persistence", "trend"):
            raise ValueError(f"unknown temperature model {self.temp_kind!r}")
        if self.rain_kind not in ("climatology", "markov", "logistic"):
            raise ValueError(f"unknown rain model {self.rain_kind!r}")

    def fit(self, rows: pl.DataFrame) -> None:
        """Fit every horizon present in ``rows`` (:func:`weather_origins`)."""
        samples = rows.filter(pl.col("horizon") == rows["horizon"].min())
        self.climate_global = float(np.mean(samples["rain_now"].to_numpy()))
        per = samples.group_by("circuit_id").agg(rain=pl.col("rain_now").sum(), n=pl.len())
        self.climate = {
            str(r["circuit_id"]): (r["rain"] + CLIMATE_PRIOR * self.climate_global)
            / (r["n"] + CLIMATE_PRIOR)
            for r in per.iter_rows(named=True)
        }
        self.temp_coef, self.temp_bounds, self.rain_coef = {}, {}, {}
        for (horizon,), part in rows.group_by("horizon"):
            key = str(horizon)
            target = (part["target_temp"] - part["track_temp_c"]).to_numpy()
            if self.temp_kind == "trend":
                coef, *_ = np.linalg.lstsq(_temp_design(part), target, rcond=None)
                self.temp_coef[key] = [float(c) for c in coef]
                residual = target - _temp_design(part) @ coef
            else:
                self.temp_coef[key] = [0.0, 0.0, 0.0]
                residual = target
            self.temp_bounds[key] = {
                str(lv): (
                    conformal_quantile(residual, (1 - lv) / 2),
                    conformal_quantile(residual, 1 - (1 - lv) / 2),
                )
                for lv in LEVELS
            }
            y = part["target_rain"].to_numpy().astype(float)
            if self.rain_kind == "markov":
                wet = part["rain_now"].to_numpy()
                self.rain_coef[key] = [
                    (float(y[~wet].sum()) + 0.5) / (float((~wet).sum()) + 1.0),
                    (float(y[wet].sum()) + 0.5) / (float(wet.sum()) + 1.0),
                ]
            elif self.rain_kind == "logistic":
                coef = logistic_fit(_rain_design(part), y, np.zeros(len(y)), self.l2)
                self.rain_coef[key] = [float(c) for c in coef]

    def predict_temp(self, rows: pl.DataFrame) -> np.ndarray:
        """Median track temperature at each row's horizon."""
        coef = np.array([self.temp_coef[str(h)] for h in rows["horizon"].to_list()])
        return rows["track_temp_c"].to_numpy() + np.sum(_temp_design(rows) * coef, axis=1)

    def temp_interval(self, rows: pl.DataFrame, level: float) -> tuple[np.ndarray, np.ndarray]:
        """Lower and upper bounds of the central ``level`` interval."""
        centre = self.predict_temp(rows)
        bounds = [self.temp_bounds[str(h)][str(level)] for h in rows["horizon"].to_list()]
        low = np.array([b[0] for b in bounds])
        high = np.array([b[1] for b in bounds])
        return centre + low, centre + high

    def predict_rain(self, rows: pl.DataFrame) -> np.ndarray:
        """Probability that it is raining at the station at each row's horizon."""
        if self.rain_kind == "climatology":
            return np.array(
                [self.climate.get(c, self.climate_global) for c in rows["circuit_id"].to_list()]
            )
        horizons = [str(h) for h in rows["horizon"].to_list()]
        if self.rain_kind == "markov":
            wet = rows["rain_now"].to_numpy()
            return np.array(
                [self.rain_coef[h][int(w)] for h, w in zip(horizons, wet, strict=True)]
            )
        coef = np.array([self.rain_coef[h] for h in horizons])
        return 1.0 / (1.0 + np.exp(-np.sum(_rain_design(rows) * coef, axis=1)))

    def forecast(self, query: WeatherQuery, horizon_min: int) -> WeatherForecast:
        """Forecast for one station reading at a trained horizon."""
        if str(horizon_min) not in self.temp_coef:
            raise ValueError(f"no model for a {horizon_min}-minute horizon")
        row = pl.DataFrame(
            {
                "circuit_id": [query.circuit_id],
                "horizon": [horizon_min],
                "track_temp_c": [query.track_temp_c],
                "air_temp_c": [query.air_temp_c],
                "humidity_pct": [query.humidity_pct],
                "rain_now": [query.raining],
                "rain_recent": [query.rained_last_10min and not query.raining],
                "temp_change": [query.temp_change_10min],
                "pressure_change": [query.pressure_change_10min],
            }
        )
        intervals = {}
        for level in LEVELS:
            low, high = self.temp_interval(row, level)
            intervals[level] = (float(low[0]), float(high[0]))
        return WeatherForecast(
            horizon_min=horizon_min,
            track_temp_c=float(self.predict_temp(row)[0]),
            track_temp_intervals=intervals,
            rain_probability=float(self.predict_rain(row)[0]),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "temp_kind": self.temp_kind,
            "rain_kind": self.rain_kind,
            "l2": self.l2,
            "temp_terms": ["constant", "temp_change_10min", "track_minus_air"],
            "temp_coef": self.temp_coef,
            "temp_bounds": {
                h: {lv: list(b) for lv, b in v.items()} for h, v in self.temp_bounds.items()
            },
            "rain_terms": list(RAIN_TERMS) if self.rain_kind == "logistic" else [],
            "rain_coef": self.rain_coef,
            "climate": self.climate,
            "climate_global": self.climate_global,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WeatherModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            temp_kind=str(data["temp_kind"]),
            rain_kind=str(data["rain_kind"]),
            l2=float(data["l2"]),
            temp_coef={h: [float(c) for c in v] for h, v in data["temp_coef"].items()},
            temp_bounds={
                h: {lv: (float(b[0]), float(b[1])) for lv, b in v.items()}
                for h, v in data["temp_bounds"].items()
            },
            rain_coef={h: [float(c) for c in v] for h, v in data["rain_coef"].items()},
            climate={str(k): float(v) for k, v in data["climate"].items()},
            climate_global=float(data["climate_global"]),
        )


def evaluate_weather(
    rows: pl.DataFrame,
    temp_kinds: Sequence[str],
    rain_kinds: Sequence[str],
    test: tuple[int, ...],
) -> dict[str, Any]:
    """Forward test on ``test`` seasons and leave-one-season-out for every kind."""
    seasons = sorted(set(rows["season"].to_list()))

    def splits() -> list[tuple[str, pl.DataFrame, pl.DataFrame]]:
        out = [
            (
                "forward",
                rows.filter(~pl.col("season").is_in(list(test))),
                rows.filter(pl.col("season").is_in(list(test))),
            )
        ]
        for season in seasons:
            out.append(
                (
                    f"season_{season}",
                    rows.filter(pl.col("season") != season),
                    rows.filter(pl.col("season") == season),
                )
            )
        return out

    report: dict[str, Any] = {
        "data": {
            "races": rows["session_id"].n_unique(),
            "origins_per_horizon": rows.filter(pl.col("horizon") == HORIZONS[0]).height,
            "rainy_races": rows.filter(pl.col("rain_now"))["session_id"].n_unique(),
            "rainy_share": round(float(np.mean(rows["rain_now"].to_numpy())), 4),
        },
        "temperature": {},
        "rain": {},
    }
    for name, train, held in splits():
        loso = name != "forward"
        key = "leave_one_season_out" if loso else "forward"
        for kind in temp_kinds:
            model = WeatherModel(temp_kind=kind, rain_kind="climatology")
            model.fit(train)
            report["temperature"].setdefault(key, {}).setdefault(kind, []).append(
                held.with_columns(
                    pred=pl.Series(model.predict_temp(held)),
                    low_80=pl.Series(model.temp_interval(held, 0.8)[0]),
                    high_80=pl.Series(model.temp_interval(held, 0.8)[1]),
                    low_95=pl.Series(model.temp_interval(held, 0.95)[0]),
                    high_95=pl.Series(model.temp_interval(held, 0.95)[1]),
                )
            )
        for kind in rain_kinds:
            model = WeatherModel(temp_kind="persistence", rain_kind=kind)
            model.fit(train)
            report["rain"].setdefault(key, {}).setdefault(kind, []).append(
                held.with_columns(p=pl.Series(model.predict_rain(held)))
            )
    for key, kinds in report["temperature"].items():
        report["temperature"][key] = {
            kind: _scored_temp(pl.concat(parts)) for kind, parts in kinds.items()
        }
    for key, kinds in report["rain"].items():
        report["rain"][key] = {
            kind: _scored_rain(pl.concat(parts)) for kind, parts in kinds.items()
        }
    return report


def _coverage(target: np.ndarray, low: pl.Series, high: pl.Series) -> float:
    return round(float(np.mean((target >= low.to_numpy()) & (target <= high.to_numpy()))), 4)


def _scored_temp(scored: pl.DataFrame) -> dict[str, Any]:
    out = {}
    for (horizon,), part in scored.group_by("horizon", maintain_order=True):
        error = (part["target_temp"] - part["pred"]).to_numpy()
        target = part["target_temp"].to_numpy()
        out[str(horizon)] = {
            "n": part.height,
            "mae": round(float(np.mean(np.abs(error))), 3),
            "bias": round(float(np.mean(error)), 3),
            "coverage_0.8": _coverage(target, part["low_80"], part["high_80"]),
            "coverage_0.95": _coverage(target, part["low_95"], part["high_95"]),
        }
    return out


def _scored_rain(scored: pl.DataFrame) -> dict[str, Any]:
    out = {}
    for (horizon,), part in scored.group_by("horizon", maintain_order=True):
        y = part["target_rain"].to_numpy().astype(float)
        p = part["p"].to_numpy()
        dry = (~part["rain_now"] & ~part["rain_recent"]).to_numpy()
        out[str(horizon)] = {
            "all": probability_metrics(y, p),
            "onset": probability_metrics(y[dry], p[dry]),
        }
    return out


__all__ = [
    "HORIZONS",
    "RAIN_TERMS",
    "WeatherModel",
    "evaluate_weather",
    "weather_origins",
]
