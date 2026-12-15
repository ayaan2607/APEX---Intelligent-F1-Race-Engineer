"""Performance anomaly detection from tyre-corrected lap times.

The pace model's own residuals are a poor alarm signal: its history adapts within
two or three laps, so a sustained loss of pace disappears from them. The detector
therefore compares each clean lap with a reference that does not adapt so fast:

* ``r = y - m``: lap time minus the tyre model's value (tyre age, fuel and track,
  warm-up, temperature, traffic), as fitted inside the pace model.
* reference: median ``r`` of the car's clean laps from ``gap`` to ``gap + window``
  clean laps back.
* ``z = (r - reference) / s``: standardised by a scale model fitted on these errors
  (:class:`DetectorScale`), positive when the car is slower than its own recent
  corrected pace.

A one-sided CUSUM accumulates ``min(z, clip) - drift`` and raises an alarm above a
threshold ``h``, then restarts. Clipping keeps one very slow lap (a mistake) from
raising an alarm alone. Laps that are not clean are not scored and leave the
statistic unchanged.

An alarm is an *inference*: "this car has been slower than its own corrected pace
of a few laps earlier, for several laps". It does not say why. On real races most
alarms come late in stints, just before a stop: tyres dropping off faster than the
tyre model's curve, which is a real loss of pace but not a fault.

Validation has no labelled anomalies, so it rests on:

1. Alarm rate on real races, per 10 car-hours of clean running. Thresholds are
   chosen on the selection seasons for several target rates (operating points);
   alarms on real races include genuine losses of pace, so this is an upper bound
   on false alarms.
2. Injection: a known loss per lap is added to a car's laps from a random lap on,
   the pace model rescores the altered race, and detection rate and delay are
   measured at each operating point.
3. A descriptive check against retirements, split by whether race control reported
   an incident involving the car (crashes give no warning in lap times).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl
from numpy.typing import NDArray

from apex.models.calibration import ABS_ERROR_FLOOR
from apex.models.pace_data import scale_design
from apex.models.tyre import canonical_sha256

FloatArray = NDArray[np.float64]

MODEL_NAME = "anomaly"
THRESHOLD_GRID = tuple(round(0.5 + 0.25 * i, 2) for i in range(79))  # 0.5 .. 20.0
INCIDENT_WORDS = re.compile(r"INCIDENT INVOLVING|COLLISION|CRASH|CONTACT")
RETIREMENT_WINDOW = 10


@dataclass(frozen=True)
class AnomalyConfig:
    """Detector and validation settings.

    Attributes:
        gap: Clean laps between a lap and the newest lap of its reference.
        window: Clean laps in the reference median.
        drift: CUSUM reference value ``k`` (standardised units per lap).
        clip: Cap on one lap's standardised error.
        alarm_rates: Target alarm rates on real races (per 10 car-hours), one
            operating point each; the first is the registered threshold.
        injected_losses: Losses per lap (s) for the injection test.
        detection_window: Clean laps after onset within which an alarm counts.
        min_laps_before: Clean laps a car must have before an injected onset.
        seed: Seed for onset laps.
    """

    gap: int = 3
    window: int = 8
    drift: float = 0.5
    clip: float = 2.5
    alarm_rates: tuple[float, ...] = (1.0, 2.0, 5.0)
    injected_losses: tuple[float, ...] = (0.3, 0.5, 1.0, 2.0)
    detection_window: int = 10
    min_laps_before: int = 5
    seed: int = 7

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "gap": self.gap,
            "window": self.window,
            "drift": self.drift,
            "clip": self.clip,
            "alarm_rates": list(self.alarm_rates),
            "injected_losses": list(self.injected_losses),
            "detection_window": self.detection_window,
            "min_laps_before": self.min_laps_before,
            "seed": self.seed,
        }

    def sha256(self) -> str:
        """Hash of the settings."""
        return canonical_sha256(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AnomalyConfig:
        """Rebuild from :meth:`to_dict`."""
        values = dict(data)
        values["alarm_rates"] = tuple(values["alarm_rates"])
        values["injected_losses"] = tuple(values["injected_losses"])
        return cls(**values)


MIN_REFERENCE_LAPS = 3


def lagged_errors(scored: pl.DataFrame, config: AnomalyConfig) -> pl.DataFrame:
    """Add ``reference`` and ``lag_error`` (``r - reference``) to scored laps.

    Rows are sorted by car-race and lap; ``lag_error`` is null until the car has
    :data:`MIN_REFERENCE_LAPS` reference laps.
    """
    return (
        scored.sort("group", "lap")
        .with_columns(
            reference=pl.col("r")
            .shift(config.gap)
            .rolling_median(config.window, min_samples=MIN_REFERENCE_LAPS)
            .over("group")
        )
        .with_columns(lag_error=pl.col("r") - pl.col("reference"))
    )


@dataclass(frozen=True)
class DetectorScale:
    """Scale of lagged errors: ``s = exp(design @ coef) * norm``.

    ``norm`` makes the standardised errors' interquartile range that of a unit
    normal (1.349), so ``drift`` and ``clip`` are in familiar units.
    """

    coef: tuple[float, ...]
    norm: float
    default_spread: float

    @classmethod
    def fit(cls, lagged: pl.DataFrame) -> DetectorScale:
        """Fit on rows of :func:`lagged_errors` (rows without an error are skipped)."""
        rows = lagged.filter(pl.col("lag_error").is_not_null())
        if rows.height == 0:
            raise ValueError("no lagged errors to fit the scale on")
        spread_value = rows["spread"].drop_nulls().drop_nans().median()
        spread = float(spread_value) if isinstance(spread_value, (int, float)) else 1.0
        design = scale_design(rows, spread)
        errors = rows["lag_error"].to_numpy()
        coef = np.linalg.lstsq(design, np.log(np.abs(errors) + ABS_ERROR_FLOOR), rcond=None)[0]
        z = errors / np.exp(design @ coef)
        q75, q25 = np.quantile(z, [0.75, 0.25])
        norm = float((q75 - q25) / 1.349)
        return cls(tuple(float(c) for c in coef), norm, spread)

    def z(self, lagged: pl.DataFrame) -> FloatArray:
        """Standardised lagged errors (NaN where there is no reference yet)."""
        s = np.exp(scale_design(lagged, self.default_spread) @ np.asarray(self.coef)) * self.norm
        errors = lagged["lag_error"].fill_null(np.nan).to_numpy().astype(np.float64)
        return np.asarray(errors / s, dtype=np.float64)

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {"coef": list(self.coef), "norm": self.norm, "default_spread": self.default_spread}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DetectorScale:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            tuple(float(c) for c in data["coef"]),
            float(data["norm"]),
            float(data["default_spread"]),
        )


def cusum(
    z: FloatArray, groups: Sequence[str], drift: float, clip: float, h: float
) -> tuple[FloatArray, NDArray[np.bool_]]:
    """One-sided CUSUM per group (rows in lap order within each group).

    Returns:
        The statistic after each row and whether an alarm was raised there (the
        statistic restarts at 0 after an alarm).
    """
    stat = np.zeros(z.size)
    alarm = np.zeros(z.size, dtype=bool)
    current = 0.0
    previous: str | None = None
    for i, (value, group) in enumerate(zip(z, groups, strict=True)):
        if group != previous:
            current, previous = 0.0, group
        if np.isfinite(value):
            current = max(0.0, current + min(float(value), clip) - drift)
        if current > h:
            alarm[i] = True
            stat[i] = current
            current = 0.0
        else:
            stat[i] = current
    return stat, alarm


def detect(
    scored: pl.DataFrame, scale: DetectorScale, config: AnomalyConfig, h: float
) -> pl.DataFrame:
    """Add ``z``, ``cusum`` and ``alarm`` to laps scored by the pace model."""
    lagged = lagged_errors(scored, config)
    z = scale.z(lagged)
    stat, alarm = cusum(z, lagged["group"].to_list(), config.drift, config.clip, h)
    return lagged.with_columns(
        pl.Series("z", z), pl.Series("cusum", stat), pl.Series("alarm", alarm)
    )


def car_hours(scored: pl.DataFrame) -> float:
    """Clean running scored, in car-hours (sum of lap times)."""
    return float(scored["y"].sum()) / 3600.0


def alarm_rate(alarms: pl.DataFrame) -> float:
    """Alarms per 10 car-hours of clean running."""
    hours = car_hours(alarms)
    if hours <= 0:
        raise ValueError("no clean running to measure alarms on")
    return 10.0 * int(alarms["alarm"].sum()) / hours


def choose_threshold(
    scored: pl.DataFrame, scale: DetectorScale, config: AnomalyConfig, target: float
) -> float:
    """Smallest threshold on :data:`THRESHOLD_GRID` with an alarm rate at most ``target``.

    Raises:
        ValueError: If no threshold on the grid meets it.
    """
    for h in THRESHOLD_GRID:
        if alarm_rate(detect(scored, scale, config, h)) <= target:
            return h
    raise ValueError(f"no threshold up to {THRESHOLD_GRID[-1]} meets {target} per 10 car-hours")


def choose_onsets(laps: pl.DataFrame, config: AnomalyConfig) -> pl.DataFrame:
    """One random onset lap per car-race with enough clean laps before and after.

    Returns:
        ``group`` and ``onset_lap``.
    """
    rng = np.random.default_rng(config.seed)
    ranked = laps.sort("group", "lap").with_columns(
        rank=pl.int_range(pl.len()).over("group"), count=pl.len().over("group")
    )
    eligible = ranked.filter(
        (pl.col("rank") >= config.min_laps_before)
        & (pl.col("rank") < pl.col("count") - config.detection_window)
    )
    rows = []
    for group, frame in sorted(
        eligible.group_by("group", maintain_order=True), key=lambda g: g[0]
    ):
        laps_available = frame["lap"].to_list()
        rows.append({"group": str(group[0]), "onset_lap": int(rng.choice(laps_available))})
    return pl.DataFrame(rows, schema={"group": pl.String, "onset_lap": pl.Int64})


def inject(laps: pl.DataFrame, onsets: pl.DataFrame, loss_s: float) -> pl.DataFrame:
    """Add ``loss_s`` to every lap from each car's onset lap on (other cars unchanged)."""
    return (
        laps.join(onsets, on="group", how="left")
        .with_columns(
            y=pl.when(pl.col("lap") >= pl.col("onset_lap"))
            .then(pl.col("y") + loss_s)
            .otherwise(pl.col("y"))
        )
        .drop("onset_lap")
    )


def detection_summary(
    alarms: pl.DataFrame, onsets: pl.DataFrame, config: AnomalyConfig
) -> dict[str, Any]:
    """Detection rate and delay of injected losses.

    Delay counts clean laps from the onset lap (1: alarm on the onset lap itself).
    """
    ranked = alarms.join(onsets, on="group", how="inner")
    post = ranked.filter(pl.col("lap") >= pl.col("onset_lap")).with_columns(
        delay=pl.int_range(1, pl.len() + 1).over("group")
    )
    first = (
        post.filter(pl.col("alarm") & (pl.col("delay") <= config.detection_window))
        .group_by("group")
        .agg(pl.col("delay").min())
    )
    cars = onsets["group"].n_unique()
    detected = first.height
    before = ranked.filter((pl.col("lap") < pl.col("onset_lap")) & pl.col("alarm")).height
    delays = first["delay"].to_numpy()
    return {
        "cars": cars,
        "detected": detected,
        "detection_rate": round(detected / cars, 4) if cars else None,
        "median_delay_laps": float(np.median(delays)) if detected else None,
        "alarms_before_onset": before,
    }


def classify_retirements(retirements: pl.DataFrame, messages: pl.DataFrame) -> pl.DataFrame:
    """Label each retirement ``incident`` or ``no_incident_message``.

    Args:
        retirements: ``session_id``, ``driver_id``, ``car_number``, ``last_lap``
            (laps completed).
        messages: Race-control ``session_id``, ``lap_number``, ``message``.

    Returns:
        ``retirements`` with ``cause``: ``incident`` when a message from one lap
        before to two laps after the last completed lap names the car (``N (``) and
        reports an incident, collision, crash or contact; otherwise
        ``no_incident_message`` (a failure, a solo crash race control did not
        describe, or anything else: not a diagnosis).
    """
    by_session: dict[str, list[tuple[int, str]]] = {}
    for row in messages.iter_rows(named=True):
        if row["lap_number"] is None:
            continue
        by_session.setdefault(row["session_id"], []).append(
            (int(row["lap_number"]), str(row["message"]).upper())
        )
    causes = []
    for row in retirements.iter_rows(named=True):
        car = re.compile(rf"\b{int(row['car_number'])} \(")
        last = int(row["last_lap"])
        hit = any(
            last - 1 <= lap <= last + 2 and car.search(text) and INCIDENT_WORDS.search(text)
            for lap, text in by_session.get(row["session_id"], [])
        )
        causes.append("incident" if hit else "no_incident_message")
    return retirements.with_columns(pl.Series("cause", causes, dtype=pl.String))


def retirement_check(alarms: pl.DataFrame, retirements: pl.DataFrame) -> dict[str, Any]:
    """Share of retirements preceded by an alarm, by cause, with a base rate.

    A retirement is preceded by an alarm when one was raised on the car's last
    :data:`RETIREMENT_WINDOW` scored clean laps. The base rate is the share of
    finishers' windows of the same length with an alarm, from the per-lap alarm
    rate among cars that did not retire.
    """
    retired_groups = retirements.with_columns(
        group=pl.concat_str("session_id", "driver_id", separator="/")
    )
    scored_sessions = alarms["session_id"].unique().to_list()
    in_scope = retired_groups.filter(pl.col("session_id").is_in(scored_sessions))
    last_laps = (
        alarms.sort("group", "lap")
        .group_by("group")
        .agg(pl.col("alarm").tail(RETIREMENT_WINDOW).any().alias("alarm_before"))
    )
    joined = in_scope.join(last_laps, on="group", how="left")
    out: dict[str, Any] = {}
    for cause in ("incident", "no_incident_message"):
        subset = joined.filter(pl.col("cause") == cause)
        observed = subset.filter(pl.col("alarm_before").is_not_null())
        out[cause] = {
            "retirements": subset.height,
            "with_scored_laps": observed.height,
            "alarm_before": int(observed["alarm_before"].sum()),
        }
    finishers = alarms.filter(~pl.col("group").is_in(in_scope["group"].to_list()))
    per_lap = float(np.mean(finishers["alarm"].to_numpy())) if finishers.height else 0.0
    out["finisher_window_rate"] = round(1.0 - (1.0 - per_lap) ** RETIREMENT_WINDOW, 4)
    return out


def evaluate_detector(
    selection_scored: pl.DataFrame,
    test_laps: pl.DataFrame,
    score: Callable[[pl.DataFrame], pl.DataFrame],
    retirements: pl.DataFrame | None,
    config: AnomalyConfig,
) -> tuple[dict[str, Any], DetectorScale, tuple[float, ...]]:
    """Fit the scale, choose thresholds and run the alarm, injection and retirement checks.

    Args:
        selection_scored: Out-of-fold scored laps of the selection seasons (the
            scale and thresholds are fitted on these).
        test_laps: Prepared laps of the test seasons.
        score: The pace model fitted and calibrated on the selection seasons
            (``laps -> scored laps``); it rescores races with injected losses.
        retirements: Classified retirements (:func:`classify_retirements`), or None.
        config: Settings.

    Returns:
        The report, the scale and the threshold of each operating point.
    """
    scale = DetectorScale.fit(lagged_errors(selection_scored, config))
    thresholds = tuple(
        choose_threshold(selection_scored, scale, config, rate) for rate in config.alarm_rates
    )
    test_scored = score(test_laps)
    onsets = choose_onsets(test_laps, config)
    injected = {loss: score(inject(test_laps, onsets, loss)) for loss in config.injected_losses}
    points = []
    for rate, h in zip(config.alarm_rates, thresholds, strict=True):
        test_alarms = detect(test_scored, scale, config, h)
        injection = {"0.0": detection_summary(test_alarms, onsets, config)}
        for loss, rescored in injected.items():
            injection[str(loss)] = detection_summary(
                detect(rescored, scale, config, h), onsets, config
            )
        point: dict[str, Any] = {
            "target_alarms_per_10h": rate,
            "threshold": h,
            "selection_alarms_per_10h": round(
                alarm_rate(detect(selection_scored, scale, config, h)), 4
            ),
            "test_alarms_per_10h": round(alarm_rate(test_alarms), 4),
            "injection": injection,
        }
        if retirements is not None:
            alarms = pl.concat(
                [detect(selection_scored, scale, config, h), test_alarms], how="diagonal_relaxed"
            )
            point["retirements"] = retirement_check(alarms, retirements)
        points.append(point)
    report = {
        "config": config.to_dict(),
        "scale": scale.to_dict(),
        "selection_car_hours": round(car_hours(selection_scored), 1),
        "test_car_hours": round(car_hours(test_scored), 1),
        "injected_cars": onsets.height,
        "operating_points": points,
    }
    return report, scale, thresholds


@dataclass(frozen=True)
class AnomalyDetector:
    """A calibrated detector, tied to one pace model version.

    ``threshold`` is the registered operating point (the first alarm rate).
    """

    config: AnomalyConfig
    scale: DetectorScale
    threshold: float
    pace_version: int | None
    name: str = MODEL_NAME
    version: int | None = None

    def detect(self, scored: pl.DataFrame) -> pl.DataFrame:
        """Alarms on laps scored by the pace model this detector was calibrated with."""
        return detect(scored, self.scale, self.config, self.threshold)

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "name": self.name,
            "config": self.config.to_dict(),
            "scale": self.scale.to_dict(),
            "threshold": self.threshold,
            "pace_version": self.pace_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], version: int | None = None) -> AnomalyDetector:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            config=AnomalyConfig.from_dict(data["config"]),
            scale=DetectorScale.from_dict(data["scale"]),
            threshold=float(data["threshold"]),
            pace_version=data["pace_version"],
            name=str(data["name"]),
            version=version,
        )


__all__ = [
    "MODEL_NAME",
    "THRESHOLD_GRID",
    "AnomalyConfig",
    "AnomalyDetector",
    "DetectorScale",
    "alarm_rate",
    "car_hours",
    "choose_onsets",
    "choose_threshold",
    "classify_retirements",
    "cusum",
    "detect",
    "detection_summary",
    "evaluate_detector",
    "inject",
    "lagged_errors",
    "retirement_check",
]
