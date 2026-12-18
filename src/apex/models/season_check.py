"""Do the models still hold in a new season, and how should they be adapted? (decision N1).

The models learned from earlier seasons. This module scores them on the races of a new
season in race order and compares ways of adapting them. A prediction for a race uses
only races before it. The rules below were fixed before any result was seen.

**Ways** (:data:`WAYS`):

* ``old``: fitted on the earlier seasons, unchanged all season.
* ``refit``: fitted again before every race, with the new season's races so far.
* ``weighted_3`` / ``weighted_10``: the same, each new race counting 3 or 10 times.
* ``shifted``: the old model plus a correction of its mean error over the new season's
  races so far, shrunk by :data:`SHIFT_PRIOR_RACES`; intervals are taken from those races
  once there are :data:`INTERVAL_RACES` of them.

**Choice.** Per model, the way with the lowest mean loss over the development races, where
every race counts the same. A way replaces a simpler one (the order above) only if it is
at least :data:`MARGIN` better and better in more than half of the races (:func:`choose`).

**Sealed races.** :func:`load_families` reads nothing after ``last_event``. The later races
of the season stay unseen until the choice is frozen.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import polars as pl
from sqlalchemy import Engine

from apex.features.store import scan_lap_features
from apex.models import race_data as rd
from apex.models.aux_registry import AuxConfig, load_aux_data
from apex.models.calibration import NormalisedQuantiles, conformal_quantile
from apex.models.overtake import OvertakeModel, battle_pairs, tyre_frame
from apex.models.pace import NextLapModel, pace_model_from_spec
from apex.models.pace_data import scale_design
from apex.models.pace_training import _default_spread
from apex.models.pit_loss import PitLossModel
from apex.models.practice import PacePrior, WearPrior, wear_table
from apex.models.practice_registry import PracticeConfig, PracticeData, _table, load_practice_data
from apex.models.response import ResponseModel, response_rows
from apex.models.response_registry import load_attempts
from apex.models.safety_car import SafetyCarModel
from apex.models.start import StartModel, start_metrics, start_table
from apex.models.stop_policy import StopPolicy
from apex.models.stop_registry import load_stop_rows
from apex.models.tyre import RelativeModel, model_from_spec
from apex.models.tyre_data import LAP_COLUMNS, forecast_task
from apex.models.validation import HorizonIntervals, forecast, grouped_folds

Log = Callable[[str], None]

SHIFT_PRIOR_RACES = 2.0
INTERVAL_RACES = 3
SHARE_PRIORS = (10, 30, 100)
"""Weights, in stops, of the fitted neutralised share in its in-season update (N7)."""
MARGIN = 0.005
LEVEL = 0.8
TAIL = (1.0 - LEVEL) / 2.0
EPS = 1e-6
TYRE_SPEC: dict[str, Any] = {"model": "circuit_linear", "ridge": 1e5, "curvature": True}
PACE_SPEC: dict[str, Any] = {"model": "boosted", "race_window": 3}
ANCHOR_LAPS = 3
FOLDS = 5
INNER_FOLDS = 4


@dataclass(frozen=True)
class Way:
    """One way of using the new season's races.

    Attributes:
        name: Label in reports.
        copies: How often each new race counts in a refit; 0 = no refit.
        shift: Correct the old model's mean error instead.
    """

    name: str
    copies: int = 0
    shift: bool = False


WAYS = (
    Way("old"),
    Way("refit", copies=1),
    Way("weighted_3", copies=3),
    Way("weighted_10", copies=10),
    Way("shifted", shift=True),
)


class Family(Protocol):
    """One model with its data.

    ``score`` gives one row per prediction: ``event_id``, ``loss`` and ``inside`` (whether
    the 80 % interval held the value; null without intervals), plus what ``shift`` needs.
    """

    name: str
    loss: str

    def events(self) -> list[str]:
        """Races the model can be scored on."""
        ...

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """Fit on ``events``; a race in ``copies`` counts that many times."""
        ...

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """The simple models, fitted on ``events``."""
        ...

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """Score ``events``."""
        ...

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """``target`` corrected by the errors in ``seen``; ``None`` if not defined."""
        ...


def repeated(rows: pl.DataFrame, copies: Mapping[str, int]) -> pl.DataFrame:
    """Rows of a race in ``copies`` repeated that often."""
    counts = [copies.get(e, 1) for e in rows["event_id"].to_list()]
    return rows[np.repeat(np.arange(rows.height), counts)]


def copied(rows: pl.DataFrame, copies: Mapping[str, int], identity: Sequence[str]) -> pl.DataFrame:
    """Like :func:`repeated`, but each copy is a race of its own.

    For models that look at a car's earlier laps or at whole races: the ``identity``
    columns of a copy get a suffix.
    """
    parts = [rows]
    for extra in range(1, max([1, *copies.values()])):
        events = [e for e, n in copies.items() if n > extra]
        part = rows.filter(pl.col("event_id").is_in(events))
        parts.append(part.with_columns(pl.col(c) + pl.lit(f"~{extra}") for c in identity))
    return pl.concat(parts)


def _in(events: Sequence[str]) -> pl.Expr:
    return pl.col("event_id").is_in(list(events))


def _with_event(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.with_columns(event_id=pl.col("session_id").str.slice(0, 7))


def _races(frame: pl.DataFrame) -> list[str]:
    return sorted(frame["event_id"].unique().to_list())


def _scored(frame: pl.DataFrame) -> pl.DataFrame:
    """Loss and coverage from ``error`` and the interval around it."""
    return frame.with_columns(
        loss=pl.col("error").abs(),
        inside=(pl.col("error") >= pl.col("low")) & (pl.col("error") <= pl.col("high")),
    )


def _shrunk(value: float, races: int) -> float:
    return value * races / (races + SHIFT_PRIOR_RACES)


def _bounds(values: np.ndarray) -> tuple[float, float]:
    return conformal_quantile(values, TAIL), conformal_quantile(values, 1.0 - TAIL)


def _shift_error(
    seen: pl.DataFrame, target: pl.DataFrame, group: str | None = None
) -> pl.DataFrame:
    """Mean-error correction, with new intervals once enough races were seen."""
    races = len(_races(seen))
    move = _shrunk(float(np.mean(seen["error"].to_numpy())), races) if races else 0.0
    out = target.with_columns(error=pl.col("error") - move)
    if races < INTERVAL_RACES:
        return _scored(out)
    left = seen.with_columns(error=pl.col("error") - move)
    keys = out[group].unique().to_list() if group else [None]
    parts = []
    for key in keys:
        part = out if group is None else out.filter(pl.col(group) == key)
        values = (left if group is None else left.filter(pl.col(group) == key))["error"]
        if values.len() >= 50:
            low, high = _bounds(values.to_numpy())
            part = part.with_columns(low=pl.lit(low), high=pl.lit(high))
        parts.append(part)
    return _scored(pl.concat(parts))


def log_loss(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Log loss of each prediction."""
    q = np.clip(p, EPS, 1.0 - EPS)
    return np.asarray(-(y * np.log(q) + (1.0 - y) * np.log(1.0 - q)), dtype=np.float64)


def logit_shift(y: np.ndarray, p: np.ndarray, prior: float = 1.0) -> float:
    """The constant added to the log odds that fits ``y`` best (ridge ``prior``)."""
    q = np.clip(p, EPS, 1.0 - EPS)
    z = np.log(q / (1.0 - q))
    move = 0.0
    for _ in range(50):
        now = 1.0 / (1.0 + np.exp(-(z + move)))
        step = (np.sum(y - now) - prior * move) / (np.sum(now * (1.0 - now)) + prior)
        move += float(np.clip(step, -1.0, 1.0))
        if abs(step) < 1e-9:
            break
    return move


def _probabilities(rows: pl.DataFrame, y: np.ndarray, p: np.ndarray) -> pl.DataFrame:
    return rows.select("event_id").with_columns(
        y=pl.Series(y, dtype=pl.Float64),
        p=pl.Series(p, dtype=pl.Float64),
        loss=pl.Series(log_loss(y, p)),
        inside=pl.lit(None, dtype=pl.Boolean),
    )


def _shift_probability(seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame:
    if seen.is_empty():
        return target
    move = logit_shift(seen["y"].to_numpy(), seen["p"].to_numpy())
    q = np.clip(target["p"].to_numpy(), EPS, 1.0 - EPS)
    p = 1.0 / (1.0 + np.exp(-(np.log(q / (1.0 - q)) + move)))
    return _probabilities(target, target["y"].to_numpy(), p)


# ------------------------------------------------------------------- lap times


@dataclass
class TyreFamily:
    """Stint forecasts of the tyre model (seconds)."""

    laps: pl.DataFrame
    name: str = "tyre"
    loss: str = "MAE (s)"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.laps)

    def _fit(
        self, spec: Mapping[str, Any], events: Sequence[str], copies: Mapping[str, int]
    ) -> tuple[RelativeModel, HorizonIntervals]:
        def fitted(rows: pl.DataFrame) -> RelativeModel:
            model = model_from_spec(spec)
            model.fit(repeated(rows, copies).select(LAP_COLUMNS))
            return model

        rows = self.laps.filter(_in(events))
        parts = []
        for held in grouped_folds(events, FOLDS):
            task = forecast_task(rows.filter(_in(held)), ANCHOR_LAPS)
            parts.append(_with_event(forecast(fitted(rows.filter(~_in(held))), task)))
        errors = repeated(pl.concat(parts), copies)
        return fitted(rows), HorizonIntervals.calibrate(errors)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit(TYRE_SPEC, events, copies)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {kind: self._fit({"model": kind}, events, {}) for kind in ("flat", "global_linear")}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        point, intervals = model
        task = forecast_task(self.laps.filter(_in(events)), ANCHOR_LAPS)
        rows = _with_event(forecast(point, task))
        bounds = {b: v[str(LEVEL)] for b, v in intervals.bounds.items()}
        return _scored(
            rows.select("event_id", "bucket", "horizon", "error").with_columns(
                low=pl.col("bucket").replace_strict({b: v[0] for b, v in bounds.items()}),
                high=pl.col("bucket").replace_strict({b: v[1] for b, v in bounds.items()}),
            )
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """The error grows with the distance ahead, so the correction is a slope."""
        races = len(_races(seen))
        h = seen["horizon"].to_numpy().astype(float)
        slope = float(h @ seen["error"].to_numpy() / (h @ h)) if races else 0.0
        move = pl.col("horizon") * _shrunk(slope, races)
        left = seen.with_columns(error=pl.col("error") - move)
        out = target.with_columns(error=pl.col("error") - move)
        if races < INTERVAL_RACES:
            return _scored(out)
        fresh = HorizonIntervals.calibrate(left).bounds
        bounds = {b: v[str(LEVEL)] for b, v in fresh.items()}
        low = pl.col("bucket").replace_strict({b: v[0] for b, v in bounds.items()}, default=None)
        high = pl.col("bucket").replace_strict({b: v[1] for b, v in bounds.items()}, default=None)
        return _scored(
            out.with_columns(low=pl.coalesce(low, "low"), high=pl.coalesce(high, "high"))
        )


@dataclass
class _Pace:
    model: NextLapModel
    quantiles: NormalisedQuantiles
    spread: float


@dataclass
class PaceFamily:
    """Next-lap forecasts of the pace model (seconds)."""

    laps: pl.DataFrame
    seed: int = 7
    name: str = "pace"
    loss: str = "MAE (s)"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.laps)

    def _fit(
        self, spec: Mapping[str, Any], events: Sequence[str], copies: Mapping[str, int]
    ) -> _Pace:
        def fitted(rows: pl.DataFrame) -> NextLapModel:
            model = pace_model_from_spec(spec, self.seed)
            model.fit(copied(rows, copies, ("session_id", "group", "stint")))
            return model

        rows = self.laps.filter(_in(events))
        parts = [
            fitted(rows.filter(~_in(held))).score(rows.filter(_in(held)))
            for held in grouped_folds(events, INNER_FOLDS)
        ]
        oof = repeated(pl.concat(parts), copies)
        spread = _default_spread(oof)
        quantiles = NormalisedQuantiles.calibrate(
            oof["error"].to_numpy(), scale_design(oof, spread), (TAIL, 1.0 - TAIL)
        )
        return _Pace(fitted(rows), quantiles, spread)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit(PACE_SPEC, events, copies)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {
            "persistence": self._fit({"model": "persistence"}, events, {}),
            "tyre_persistence": self._fit(
                {"model": "tyre_persistence", "race_window": 3}, events, {}
            ),
        }

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = model.model.score(self.laps.filter(_in(events)))
        scale = model.quantiles.scale(scale_design(rows, model.spread))
        low, high = (model.quantiles.z[lv] for lv in (TAIL, 1.0 - TAIL))
        return _scored(
            rows.select("event_id", "error").with_columns(
                scale=pl.Series(scale), low=pl.Series(scale * low), high=pl.Series(scale * high)
            )
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """The interval keeps each lap's scale and gets new standardised bounds."""
        races = len(_races(seen))
        move = _shrunk(float(np.mean(seen["error"].to_numpy())), races) if races else 0.0
        out = target.with_columns(error=pl.col("error") - move)
        if races >= INTERVAL_RACES:
            low, high = _bounds(((seen["error"] - move) / seen["scale"]).to_numpy())
            out = out.with_columns(low=pl.col("scale") * low, high=pl.col("scale") * high)
        return _scored(out)


# --------------------------------------------------------------- probabilities


@dataclass
class StopFamily:
    """P(a car pits on the next lap)."""

    rows: pl.DataFrame
    name: str = "stop_policy"
    loss: str = "log loss"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.rows)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return StopPolicy("logistic").fit(repeated(self.rows.filter(_in(events)), copies))

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"rate": StopPolicy("rate").fit(self.rows.filter(_in(events)))}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = self.rows.filter(_in(events))
        return _probabilities(rows, rows["pits"].to_numpy().astype(float), model.predict(rows))

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_probability(seen, target)


@dataclass
class ResponseFamily:
    """P(the car ahead answers an undercut on the next lap)."""

    rows: pl.DataFrame
    name: str = "response"
    loss: str = "log loss"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.rows)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return ResponseModel("logistic").fit(repeated(self.rows.filter(_in(events)), copies))

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"rate": ResponseModel("rate").fit(self.rows.filter(_in(events)))}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = self.rows.filter(_in(events))
        return _probabilities(rows, rows["response"].to_numpy().astype(float), model.predict(rows))

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_probability(seen, target)


@dataclass
class HazardFamily:
    """P(a safety car or virtual safety car is deployed on a lap)."""

    rows: pl.DataFrame
    name: str = "safety_car"
    loss: str = "log loss"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.rows)

    def _fit(self, kind: str, rows: pl.DataFrame) -> SafetyCarModel:
        model = SafetyCarModel(kind=kind)
        model.fit(rows)
        return model

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit("logistic", repeated(self.rows.filter(_in(events)), copies))

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"constant": self._fit("constant", self.rows.filter(_in(events)))}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = self.rows.filter(_in(events) & pl.col("at_risk"))
        y = rows["event"].is_not_null().to_numpy().astype(float)
        return _probabilities(rows, y, model.predict(rows))

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_probability(seen, target)


@dataclass
class OvertakeFamily:
    """P(a car within 3 s passes the car ahead on the lap)."""

    laps: pl.DataFrame
    features: pl.DataFrame
    name: str = "overtake"
    loss: str = "log loss"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.laps)

    def _pairs(self, laps: pl.DataFrame, train: pl.DataFrame) -> pl.DataFrame:
        drop = ["event_id"]
        frame = tyre_frame(laps.drop(drop), train.drop(drop))
        return _with_event(battle_pairs(frame, self.features))

    def _fit(self, events: Sequence[str], copies: Mapping[str, int], **spec: Any) -> Any:
        train = self.laps.filter(_in(events))
        model = OvertakeModel(**spec)
        model.fit(repeated(self._pairs(train, train), copies))
        return model, train

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit(events, copies, kind="logistic", close=True)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"circuit": self._fit(events, {}, kind="circuit")}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        passes, train = model
        pairs = self._pairs(self.laps.filter(_in(events)), train)
        return _probabilities(
            pairs, pairs["passed"].to_numpy().astype(float), passes.predict(pairs)
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_probability(seen, target)


# -------------------------------------------------- stops, starts and weekends


@dataclass
class PitLossFamily:
    """Race time lost by a stop (seconds)."""

    stops: pl.DataFrame
    name: str = "pit_loss"
    loss: str = "MAE (s)"
    split: bool = False
    prior_stops: float = 0.0
    """With a value, a refit learns only the neutralised shares from the new season's races
    (:meth:`PitLossModel.with_season`); how often they count does not matter."""

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.stops)

    def _fit(self, events: Sequence[str], copies: Mapping[str, int], **spec: Any) -> PitLossModel:
        model = PitLossModel(**spec)
        model.fit(copied(self.stops.filter(_in(events)), copies, ("session_id",)))
        return model

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        spec = {"kind": "circuit", "recency": 1.0, "split": self.split}
        if self.prior_stops and copies:
            prior = self._fit([e for e in events if e not in copies], {}, **spec)
            season = self.stops.filter(_in([e for e in events if e in copies]))
            return prior.with_season(season, self.prior_stops)
        return self._fit(events, copies, **spec)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"global": self._fit(events, {}, kind="global")}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = model.score(self.stops.filter(_in(events)))
        key = str(LEVEL)
        return _scored(
            rows.select(
                "event_id",
                "condition",
                "error",
                low=pl.col(f"low_{key}") - pl.col("pred"),
                high=pl.col(f"high_{key}") - pl.col("pred"),
            )
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_error(seen, target, "condition")


@dataclass
class StartFamily:
    """Positions after lap 1 (ranked probability score, one value per race)."""

    table: pl.DataFrame
    name: str = "start"
    loss: str = "RPS"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.table)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        model = StartModel("latent")
        rows = self.table.filter(_in(events))
        model.fit(copied(rows, copies, ("event_id",)))
        return model

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        out = {}
        for kind in ("grid", "bucket"):
            out[kind] = StartModel(kind)
            out[kind].fit(self.table.filter(_in(events)))
        return out

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`; ``inside`` is the share of cars inside."""
        rows = []
        for event in events:
            race = self.table.filter(pl.col("event_id") == event)
            if race.height:
                found = start_metrics(model, race)
                rows.append(
                    {"event_id": event, "loss": found["rps"], "inside": found["coverage_0.8"]}
                )
        return pl.DataFrame(
            rows, schema={"event_id": pl.String, "loss": pl.Float64, "inside": pl.Float64}
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """Positions always add up to the same sum: there is no mean error to correct."""
        return None


@dataclass
class WeekendPaceFamily:
    """Race pace expected before the race (seconds per lap, against the field)."""

    data: PracticeData
    name: str = "practice_pace"
    loss: str = "MAE (s)"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(self.data.targets)

    def _fit(self, kind: str, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        model = PacePrior(kind)
        table = _table(self.data, events)
        model.fit(repeated(table.filter(_in(events)), copies))
        return model, list(events)

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit("quali", events, copies)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"form": self._fit("form", events, {})}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        prior, train = model
        rows = prior.score(_table(self.data, train).filter(_in(events)))
        seconds = pl.col("median_lap") / 100.0
        key = str(LEVEL)
        return _scored(
            rows.select(
                "event_id",
                error=pl.col("error") * seconds,
                low=(pl.col(f"low_{key}") - pl.col("pred")) * seconds,
                high=(pl.col(f"high_{key}") - pl.col("pred")) * seconds,
            )
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_error(seen, target)


@dataclass
class WearFamily:
    """Tyre wear expected before the race (seconds per lap of age)."""

    data: PracticeData
    name: str = "practice_wear"
    loss: str = "MAE (s/lap)"

    def events(self) -> list[str]:
        """See :class:`Family`."""
        return _races(wear_table(self.data.tyres, self.data.runs, 0.0))

    def _fit(self, kind: str, events: Sequence[str], copies: Mapping[str, int]) -> WearPrior:
        history = self.data.tyres.filter(_in(events))
        fuel = float(np.median(history["fuel"].to_numpy()))
        rows = wear_table(history, self.data.runs, fuel)
        model = WearPrior(kind)
        model.fit(repeated(history, copies), repeated(rows, copies))
        return model

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        """See :class:`Family`."""
        return self._fit("blend", events, copies)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        """See :class:`Family`."""
        return {"circuit": self._fit("circuit", events, {})}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        """See :class:`Family`."""
        rows = wear_table(self.data.tyres, self.data.runs, model.fuel).filter(_in(events))
        low, high = model.bounds[str(LEVEL)]
        return _scored(
            rows.select(
                "event_id", error=pl.col("wear") - pl.Series(model.predict(rows))
            ).with_columns(low=pl.lit(low), high=pl.lit(high))
        )

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        """See :class:`Family`."""
        return _shift_error(seen, target)


# ------------------------------------------------------------------ the check


FAMILIES = (
    "tyre",
    "pace",
    "stop_policy",
    "response",
    "safety_car",
    "overtake",
    "pit_loss",
    "start",
    "practice_pace",
    "practice_wear",
    "pit_loss_split",
    *(f"pit_loss_{s}k{k}" for s in ("", "split_") for k in SHARE_PRIORS),
)


def load_families(
    engine: Engine,
    data_dir: Path,
    seasons: Sequence[int],
    last_event: str,
    names: Sequence[str] = FAMILIES,
) -> list[Family]:
    """The data of the models up to and including ``last_event``; nothing later is kept.

    Args:
        engine: The database.
        data_dir: Root of the data folder.
        seasons: Seasons with tyre data, the new one last. Pit losses start in 2018.
        last_event: Last race that may be read, e.g. ``2026-11``.
        names: Which of :data:`FAMILIES`.
    """
    known = pl.col("event_id") <= last_event
    out: dict[str, Family] = {}
    if {"tyre", "pace", "safety_car", "overtake"} & set(names) or any(
        n.startswith("pit_loss") for n in names
    ):
        aux = load_aux_data(
            engine,
            data_dir,
            AuxConfig(pit_seasons=tuple(range(2018, max(seasons) + 1)), seasons=tuple(seasons)),
        )
        laps = _with_event(aux.pace_laps).filter(known)
        out["tyre"] = TyreFamily(laps)
        out["pace"] = PaceFamily(laps)
        out["overtake"] = OvertakeFamily(
            laps, _with_event(aux.features).filter(known).drop("event_id")
        )
        out["safety_car"] = HazardFamily(_with_event(aux.hazard).filter(known))
        stops = _with_event(aux.stops).filter(known)
        out["pit_loss"] = PitLossFamily(stops)
        out["pit_loss_split"] = PitLossFamily(stops, name="pit_loss_split", split=True)
        for k in SHARE_PRIORS:
            for split in (False, True):
                name = f"pit_loss_{'split_' if split else ''}k{k}"
                out[name] = PitLossFamily(stops, name=name, split=split, prior_stops=float(k))
    if "stop_policy" in names:
        out["stop_policy"] = StopFamily(load_stop_rows(data_dir, tuple(seasons)).filter(known))
    if "response" in names:
        attempts = response_rows(load_attempts(data_dir, tuple(seasons)))
        out["response"] = ResponseFamily(attempts.filter(known))
    if {"start", "practice_pace", "practice_wear"} & set(names):
        data = load_practice_data(engine, PracticeConfig(seasons=tuple(seasons)))
        for part in ("targets", "tyres", "race_laps", "runs", "short", "quali", "form"):
            setattr(data, part, getattr(data, part).filter(known))
        out["practice_pace"] = WeekendPaceFamily(data)
        out["practice_wear"] = WearFamily(data)
        lap2 = scan_lap_features(data_dir / "processed", seasons).filter(pl.col("lap") == 2)
        table = start_table(
            rd.load_grids(engine, seasons).filter(known),
            rd.lap_one(lap2.collect()).filter(known),
            data.form,
        )
        out["start"] = StartFamily(table)
    return [out[n] for n in names]


def race_means(scored: pl.DataFrame) -> pl.DataFrame:
    """``event_id``, mean ``loss``, share ``inside`` and rows of every race."""
    return (
        scored.group_by("event_id")
        .agg(
            loss=pl.col("loss").mean(),
            inside=pl.col("inside").cast(pl.Float64).mean(),
            n=pl.len(),
        )
        .sort("event_id")
    )


def difference(
    ours: pl.DataFrame, theirs: pl.DataFrame, draws: int = 4000, seed: int = 7
) -> dict[str, float]:
    """Mean race loss of ``ours`` minus ``theirs``, with a 90 % interval over races."""
    both = ours.join(theirs, on="event_id", suffix="_other")
    delta = (both["loss"] - both["loss_other"]).to_numpy()
    picks = np.random.default_rng(seed).integers(0, delta.size, (draws, delta.size))
    low, high = np.quantile(delta[picks].mean(axis=1), [0.05, 0.95])
    return {
        "mean": round(float(delta.mean()), 6),
        "low": round(float(low), 6),
        "high": round(float(high), 6),
        "better_races": int((delta < 0).sum()),
    }


def summary(races: pl.DataFrame) -> dict[str, Any]:
    """Mean loss and coverage, every race counting the same."""
    inside = races["inside"].drop_nulls()
    return {
        "races": races.height,
        "rows": int(races["n"].sum()),
        "loss": round(float(np.mean(races["loss"].to_numpy())), 6),
        "coverage_0.8": round(float(np.mean(inside.to_numpy())), 4) if inside.len() else None,
    }


def choose(races: Mapping[str, pl.DataFrame], margin: float = MARGIN) -> str:
    """The simplest way that no later way beats.

    Args:
        races: :func:`race_means` per way.
        margin: How much lower the mean loss must be (relative). The later way must also
            be better in more than half of the races, so one race cannot decide.
    """
    names = [w.name for w in WAYS if w.name in races]
    chosen = names[0]
    for name in names[1:]:
        found = difference(races[name], races[chosen], draws=1)
        enough = -margin * float(np.mean(races[chosen]["loss"].to_numpy()))
        if found["mean"] <= enough and found["better_races"] > races[chosen].height / 2:
            chosen = name
    return chosen


@dataclass(frozen=True)
class DriftRules:
    """When to warn that a model has become less accurate.

    Chosen on 2025, a season without new cars, for few false alarms; set before races
    12-23 of 2026 were seen. Each reason must also hold in more than half of the window's
    races, so that one odd race does not warn.

    Attributes:
        window: Latest races looked at together.
        min_races: No warning before this many races.
        worse: Mean loss above the reference season's, relative.
        z: The same difference in standard errors of the reference season's race losses.
        low_coverage: Share of results inside the 80 % intervals.
    """

    window: int = 6
    min_races: int = 4
    worse: float = 0.10
    z: float = 1.645
    low_coverage: float = 0.65


WORSE_THAN_BEFORE = "less accurate than last season"
NO_BETTER_THAN_SIMPLE = "no better than the simple model"
INTERVALS_TOO_NARROW = "results fall outside the intervals too often"


def drift(
    races: pl.DataFrame,
    baseline: pl.DataFrame,
    reference: pl.DataFrame,
    rules: DriftRules | None = None,
) -> pl.DataFrame:
    """After each race: the warnings that its latest races justify.

    Args:
        races: :func:`race_means` of the model in the running season.
        baseline: The same for the simple model.
        reference: The model's race means in the season before, also unseen in training.
        rules: When to warn.
    """
    rules = rules or DriftRules()
    level = reference["loss"].to_numpy()
    rows = []
    both = races.join(baseline.select("event_id", simple="loss"), on="event_id", how="left").sort(
        "event_id"
    )
    for last in range(1, both.height + 1):
        part = both[max(0, last - rules.window) : last]
        losses = part["loss"].to_numpy()
        loss = float(np.mean(losses))
        half = part.height / 2
        simple = part["simple"].drop_nulls().to_numpy()
        inside = part["inside"].drop_nulls().to_numpy()
        found = []
        if part.height >= rules.min_races:
            excess = loss - float(level.mean())
            error = float(level.std(ddof=1)) / np.sqrt(part.height)
            worse = excess > rules.worse * level.mean() and excess > rules.z * error
            if worse and (losses > np.median(level)).sum() > half:
                found.append(WORSE_THAN_BEFORE)
            known = simple.size == part.height
            if known and loss >= simple.mean() and (losses >= simple).sum() > half:
                found.append(NO_BETTER_THAN_SIMPLE)
            low = inside.size and inside.mean() < rules.low_coverage
            if low and (inside < LEVEL).sum() > half:
                found.append(INTERVALS_TOO_NARROW)
        rows.append(
            {
                "event_id": part["event_id"][-1],
                "loss": round(loss, 5),
                "expected": round(float(level.mean()), 5),
                "simple": round(float(simple.mean()), 5) if simple.size else None,
                "coverage": round(float(inside.mean()), 4) if inside.size else None,
                "warnings": found,
            }
        )
    return pl.DataFrame(
        rows,
        schema={
            "event_id": pl.String,
            "loss": pl.Float64,
            "expected": pl.Float64,
            "simple": pl.Float64,
            "coverage": pl.Float64,
            "warnings": pl.List(pl.String),
        },
    )


SIMPLE = {
    "tyre": "global_linear",
    "pace": "persistence",
    "stop_policy": "rate",
    "response": "rate",
    "safety_car": "constant",
    "overtake": "circuit",
    "pit_loss": "global",
    "start": "grid",
    "practice_pace": "form",
    "practice_wear": "circuit",
}
"""The simple model that each model must beat."""


def check_drift(
    family: Family, season: int, last_event: str, rules: DriftRules | None = None
) -> pl.DataFrame:
    """:func:`drift` of the model fitted on the seasons before ``season``.

    The reference is the season before, scored by a model that had not seen it.
    """

    def scored(year: int) -> tuple[pl.DataFrame, pl.DataFrame]:
        usable = family.events()
        history = [e for e in usable if int(e[:4]) < year]
        races = [e for e in usable if int(e[:4]) == year and e <= last_event]
        simple = family.baselines(history)[SIMPLE[family.name]]
        return (
            race_means(family.score(family.fit(history, {}), races)),
            race_means(family.score(simple, races)),
        )

    reference, _ = scored(season - 1)
    races, baseline = scored(season)
    return drift(races, baseline, reference, rules)


@dataclass
class FamilyCheck:
    """Race-by-race losses of every way and baseline of one model."""

    family: str
    loss: str
    races: dict[str, pl.DataFrame]
    baselines: dict[str, pl.DataFrame]
    skipped: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def report(self) -> dict[str, Any]:
        """JSON-ready summary."""
        ways = {}
        for name, races in self.races.items():
            ways[name] = summary(races)
            if name != "old":
                ways[name]["against_old"] = difference(races, self.races["old"])
        return {
            "loss": self.loss,
            "ways": ways,
            "baselines": {k: summary(v) for k, v in self.baselines.items()},
            "chosen": choose(self.races),
            "per_race": {
                k: {e: round(v, 5) for e, v in r.select("event_id", "loss").iter_rows()}
                for k, r in (self.races | self.baselines).items()
            },
            "skipped": self.skipped,
            "seconds": round(self.seconds, 1),
        }


def check_family(
    family: Family,
    season: int,
    targets: Sequence[str],
    ways: Sequence[Way] = WAYS,
    log: Log = print,
) -> FamilyCheck:
    """Score ``targets`` in race order with every way and baseline.

    Args:
        family: The model and its data.
        season: The new season.
        targets: Races of that season to score.
        ways: Ways to compare; ``old`` is always scored.
        log: Progress callback.
    """
    started = time.perf_counter()
    usable = family.events()
    history = [e for e in usable if int(e[:4]) < season]
    fresh = [e for e in usable if int(e[:4]) == season]
    scored = [e for e in targets if e in fresh]
    old = family.fit(history, {})
    by_old = {e: family.score(old, [e]) for e in fresh if e <= max(scored)}
    parts: dict[str, list[pl.DataFrame]] = {w.name: [] for w in ways}
    parts["old"] = [by_old[e] for e in scored]
    simple: dict[str, list[pl.DataFrame]] = {}
    for event in scored:
        seen = [e for e in fresh if e < event]
        for name, model in family.baselines([*history, *seen]).items():
            simple.setdefault(name, []).append(family.score(model, [event]))
        for way in ways:
            if way.copies:
                if seen:
                    model = family.fit([*history, *seen], dict.fromkeys(seen, way.copies))
                    parts[way.name].append(family.score(model, [event]))
                else:
                    parts[way.name].append(by_old[event])
            elif way.shift:
                past = pl.concat([by_old[e] for e in seen]) if seen else by_old[event].clear()
                moved = family.shift(past, by_old[event])
                if moved is not None:
                    parts[way.name].append(moved)
        log(f"{family.name}: {event} after {len(seen)} races of {season}")
    return FamilyCheck(
        family=family.name,
        loss=family.loss,
        races={k: race_means(pl.concat(v)) for k, v in parts.items() if v},
        baselines={k: race_means(pl.concat(v)) for k, v in simple.items()},
        skipped=[e for e in targets if e not in fresh],
        seconds=time.perf_counter() - started,
    )


def adapted_model(family: Family, way: str, season: int, until: str) -> tuple[Any, list[str]]:
    """The model this way gives before race ``until``, as it would be used or registered.

    Only the overtaking model can be ``shifted``: there the correction of the log odds is
    the same as moving the model's constant.

    Returns:
        What the family's ``fit`` returns, and the races it was fitted on.
    """
    rule = next(w for w in WAYS if w.name == way)
    usable = [e for e in family.events() if e < until]
    history = [e for e in usable if int(e[:4]) < season]
    seen = [e for e in usable if int(e[:4]) == season]
    if rule.copies:
        return family.fit(usable, dict.fromkeys(seen, rule.copies)), usable
    model = family.fit(history, {})
    if rule.shift:
        if not isinstance(family, OvertakeFamily):
            raise ValueError(f"a shifted {family.name} model cannot be used")
        if seen:
            past = family.score(model, seen)
            passes = model[0]
            passes.coef[0] += logit_shift(past["y"].to_numpy(), past["p"].to_numpy())
    return model, history


__all__ = [
    "FAMILIES",
    "SIMPLE",
    "WAYS",
    "DriftRules",
    "Family",
    "FamilyCheck",
    "Way",
    "adapted_model",
    "check_drift",
    "check_family",
    "choose",
    "copied",
    "difference",
    "drift",
    "load_families",
    "logit_shift",
    "race_means",
    "repeated",
    "summary",
]
