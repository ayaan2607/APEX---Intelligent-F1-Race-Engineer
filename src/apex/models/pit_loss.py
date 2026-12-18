"""Pit-stop time loss (auxiliary model for the simulator).

Measured loss of one stop on in-lap ``L`` (decision A1)::

    loss = (t_L + t_L+1) - field(L, L+1) - 2 * offset

* ``field(L, L+1)``: median over cars that did not pit on either lap of their
  ``t_L + t_L+1``, so a stop under a safety car is compared with the field's slow
  laps, not with green laps.
* ``offset``: the pitting car's median time minus the field median on its nearby
  green laps (``L-6 .. L+7`` without ``L-1 .. L+2``), so a car's own pace is not
  counted as pit loss.

A stop is *neutralised* when ``L`` or ``L+1`` was neutralised
(:func:`apex.models.aux_data.neutralised_laps`). Stops on lap 1, stops with a pit
lane time above :data:`MAX_LANE_S` (red-flag stops, problems) and stops without
enough reference laps are left out and counted.

Model (``circuit`` kind): each race's median green loss; per circuit, the
recency-weighted median of its races, blended with the global weighted median (so
one wet race or one odd season does not move it); a neutralised stop costs a
fitted fraction of the green loss. With ``split``, a safety car and a VSC each get
their own fraction (column ``neutral_kind`` of the stops, known from 2023 on through
:func:`neutral_kinds`); a kind without stops keeps the common fraction (decision N5).
Intervals are empirical residual quantiles per condition (finite-sample corrected).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import polars as pl

from apex.models.aux_data import neutralised_laps
from apex.models.calibration import conformal_quantile
from apex.models.protocols import PitLossEstimate

MAX_LANE_S = 50.0
OFFSET_WINDOW = (-6, 7)
OFFSET_EXCLUDE = (-1, 2)
MIN_OFFSET_LAPS = 3
MIN_FIELD_CARS = 5
LEVELS = (0.8, 0.95)
CONDITIONS = ("green", "neutralised")
NEUTRAL_KINDS = ("safety_car", "vsc")
_SEVERITY = {"vsc": 1, "safety_car": 2}


def neutral_kinds(features: pl.DataFrame) -> pl.DataFrame:
    """The kind of neutralisation each car saw on each race lap (from the lap features).

    Returns:
        ``session_id, driver_id, lap, kind`` with kind ``safety_car``, ``vsc`` or null
        (green, a VSC ending, a red flag or unknown).
    """
    status = pl.col("label_track_status_worst")
    return features.select(
        "session_id",
        "driver_id",
        "lap",
        kind=pl.when(status == "safety_car")
        .then(pl.lit("safety_car"))
        .when(status == "vsc")
        .then(pl.lit("vsc"))
        .otherwise(None),
    )


def with_neutral_kind(stops: pl.DataFrame, kinds: pl.DataFrame) -> pl.DataFrame:
    """``neutral_kind`` of each neutralised stop: the more severe of its in-lap and out-lap.

    Green stops and stops without lap features (before 2023) get null.
    """
    own = kinds.select("session_id", "driver_id", "lap", k0="kind")
    after = kinds.select("session_id", "driver_id", lap=pl.col("lap") - 1, k1="kind")
    out = stops.join(own, on=["session_id", "driver_id", "lap"], how="left").join(
        after, on=["session_id", "driver_id", "lap"], how="left"
    )
    worst = pl.max_horizontal(
        pl.col("k0").replace_strict(_SEVERITY, default=0),
        pl.col("k1").replace_strict(_SEVERITY, default=0),
    )
    kind = (
        pl.when(pl.col("condition") != "neutralised")
        .then(None)
        .when(worst == 2)
        .then(pl.lit("safety_car"))
        .when(worst == 1)
        .then(pl.lit("vsc"))
        .otherwise(None)
    )
    return out.with_columns(neutral_kind=kind).drop("k0", "k1")


def weighted_median(values: pl.Series, weights: pl.Series) -> float:
    """Smallest value at which the cumulative weight reaches half the total."""
    order = np.argsort(values.to_numpy())
    v = values.to_numpy()[order]
    w = weights.to_numpy()[order]
    cumulative = np.cumsum(w)
    return float(v[np.searchsorted(cumulative, 0.5 * cumulative[-1])])


def stop_losses(laps: pl.DataFrame, pits: pl.DataFrame) -> tuple[pl.DataFrame, dict[str, int]]:
    """Measured loss of every usable race pit stop.

    Args:
        laps: :func:`apex.models.aux_data.load_laps`.
        pits: :func:`apex.models.aux_data.load_pit_stops`.

    Returns:
        ``session_id, circuit_id, season, driver_id, lap, condition, loss`` and the
        counts of stops left out by reason.
    """
    excluded = {"lap_1": 0, "long_lane_time": 0, "missing_lap_time": 0, "no_reference": 0}
    neutral = neutralised_laps(laps)
    timed = laps.join(neutral, on=["session_id", "lap"], how="left")
    pit_laps = pits.select(
        "session_id", "driver_id", pl.concat_list(pl.col("lap"), pl.col("lap") + 1).alias("lap")
    ).explode("lap", empty_as_null=True)
    pitted = pit_laps.unique().with_columns(pitted=pl.lit(True))
    timed = timed.join(pitted, on=["session_id", "driver_id", "lap"], how="left").with_columns(
        pitted=pl.col("pitted").fill_null(False)
    )

    stops = pits.unique(["session_id", "driver_id", "lap"])
    excluded["lap_1"] = stops.filter(pl.col("lap") <= 1).height
    stops = stops.filter(pl.col("lap") > 1)
    long_lane = pl.col("lane_s").is_null() | (pl.col("lane_s") > MAX_LANE_S)
    excluded["long_lane_time"] = stops.filter(long_lane).height
    stops = stops.filter(~long_lane)

    own = timed.select("session_id", "driver_id", "lap", "y")
    pair = (
        stops.select("session_id", "circuit_id", "season", "driver_id", "lap")
        .join(own, on=["session_id", "driver_id", "lap"], how="left")
        .join(
            own.with_columns(lap=pl.col("lap") - 1).rename({"y": "y_next"}),
            on=["session_id", "driver_id", "lap"],
            how="left",
        )
    )
    missing = pl.col("y").is_null() | pl.col("y_next").is_null()
    excluded["missing_lap_time"] = pair.filter(missing).height
    pair = pair.filter(~missing).with_columns(pit_time=pl.col("y") + pl.col("y_next"))

    # Field reference for laps L and L+1: cars that did not pit on either lap.
    clean = timed.filter(~pl.col("pitted") & pl.col("y").is_not_null())
    both = clean.join(
        clean.select("session_id", "driver_id", (pl.col("lap") - 1).alias("lap"), "y").rename(
            {"y": "y_next"}
        ),
        on=["session_id", "driver_id", "lap"],
        how="inner",
    )
    field_ref = both.group_by("session_id", "lap").agg(
        field_time=(pl.col("y") + pl.col("y_next")).median(), field_cars=pl.len()
    )
    neutral_pair = neutral.join(
        neutral.select("session_id", (pl.col("lap") - 1).alias("lap"), "neutral").rename(
            {"neutral": "neutral_next"}
        ),
        on=["session_id", "lap"],
        how="left",
    ).select(
        "session_id",
        "lap",
        stop_neutral=pl.col("neutral") | pl.col("neutral_next").fill_null(False),
    )

    # The car's pace relative to the field on nearby green laps.
    green = timed.filter(~pl.col("neutral").fill_null(True) & ~pl.col("pitted")).select(
        "session_id",
        "driver_id",
        pl.col("lap").alias("ref_lap"),
        (pl.col("y") - pl.col("field_median")).alias("rel"),
    )
    window = pair.select("session_id", "driver_id", "lap").join(
        green, on=["session_id", "driver_id"], how="inner"
    )
    offset = (
        window.filter(
            (pl.col("ref_lap") - pl.col("lap")).is_between(*OFFSET_WINDOW)
            & ~(pl.col("ref_lap") - pl.col("lap")).is_between(*OFFSET_EXCLUDE)
        )
        .group_by("session_id", "driver_id", "lap")
        .agg(offset=pl.col("rel").median(), offset_laps=pl.len())
    )
    measured = (
        pair.join(field_ref, on=["session_id", "lap"], how="left")
        .join(neutral_pair, on=["session_id", "lap"], how="left")
        .join(offset, on=["session_id", "driver_id", "lap"], how="left")
    )
    usable = (
        pl.col("field_time").is_not_null()
        & (pl.col("field_cars") >= MIN_FIELD_CARS)
        & (pl.col("offset_laps").fill_null(0) >= MIN_OFFSET_LAPS)
    )
    excluded["no_reference"] = measured.filter(~usable).height
    result = (
        measured.filter(usable)
        .with_columns(
            loss=pl.col("pit_time") - pl.col("field_time") - 2.0 * pl.col("offset"),
            condition=pl.when(pl.col("stop_neutral").fill_null(False))
            .then(pl.lit("neutralised"))
            .otherwise(pl.lit("green")),
        )
        .select("session_id", "circuit_id", "season", "driver_id", "lap", "condition", "loss")
        .sort("session_id", "driver_id", "lap")
    )
    return result, excluded


@dataclass
class PitLossModel:
    """Pit-loss estimates per circuit and condition, with residual intervals.

    Attributes:
        kind: ``global`` (one median for every stop, the baseline) or ``circuit``.
        recency: Weight of a race ``k`` seasons before the newest training season is
            ``recency ** k``.
        shrinkage: Weight (in races of the newest season) of the global value
            blended into each circuit's estimate.
        split: A fraction each for a safety car and a VSC (:data:`NEUTRAL_KINDS`).
    """

    kind: str = "circuit"
    recency: float = 0.7
    shrinkage: float = 1.0
    split: bool = False
    global_green: float = 0.0
    neutral_factor: float = 1.0
    kind_factors: dict[str, float] = field(default_factory=dict)
    season_update: dict[str, Any] = field(default_factory=dict)
    circuits: dict[str, float] = field(default_factory=dict)
    bounds: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)
    trained_through: int = 0

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in ("global", "circuit"):
            raise ValueError(f"unknown pit-loss model {self.kind!r}")

    def _point_fit(self, stops: pl.DataFrame) -> None:
        if stops.height == 0:
            raise ValueError("no stops to fit on")
        self.trained_through = int(np.max(stops["season"].to_numpy()))
        if self.kind == "global":
            self.global_green = float(np.median(stops["loss"].to_numpy()))
            self.neutral_factor = 1.0
            self.circuits = {}
            return
        green = stops.filter(pl.col("condition") == "green")
        if green.height == 0:
            raise ValueError("no green stops to fit on")
        races = green.group_by("session_id", "circuit_id", "season").agg(
            race_loss=pl.col("loss").median()
        )
        races = races.with_columns(
            w=pl.lit(self.recency) ** (self.trained_through - pl.col("season"))
        )
        self.global_green = weighted_median(races["race_loss"], races["w"])
        self.circuits = {}
        for (circuit,), group in races.group_by("circuit_id"):
            weight = float(group["w"].sum())
            local = weighted_median(group["race_loss"], group["w"])
            self.circuits[str(circuit)] = (weight * local + self.shrinkage * self.global_green) / (
                weight + self.shrinkage
            )
        neutral = stops.filter(pl.col("condition") == "neutralised")
        if neutral.height:
            green_est = self._green(neutral["circuit_id"].to_list())
            ratio = neutral["loss"].to_numpy() / green_est
            self.neutral_factor = float(np.median(ratio))
        else:
            self.neutral_factor = 1.0
        self.kind_factors = {}
        if self.split and neutral.height and "neutral_kind" in neutral.columns:
            kinds = neutral["neutral_kind"].to_numpy()
            for kind in NEUTRAL_KINDS:
                mask = kinds == kind
                if mask.any():
                    self.kind_factors[kind] = float(np.median(ratio[mask]))

    def with_season(self, stops: pl.DataFrame, prior_stops: float) -> PitLossModel:
        """A copy whose neutralised shares also learn from a season's earlier stops (N7).

        Each share becomes ``(k * prior + n * median) / (k + n)``: ``prior`` is this
        model's share, ``median`` that of the ``n`` neutralised stops of ``stops`` and
        ``k`` = ``prior_stops``. The green estimates stay. In a split model a safety car
        and a VSC learn only from their own stops.

        Args:
            stops: The season's stops before the race to predict (``condition``,
                ``circuit_id``, ``loss``, and ``neutral_kind`` for a split model).
            prior_stops: Weight of the fitted share, in stops.
        """
        if prior_stops <= 0:
            raise ValueError("prior_stops must be positive")
        neutral = stops.filter(pl.col("condition") == "neutralised")
        ratio = (
            neutral["loss"].to_numpy() / self._green(neutral["circuit_id"].to_list())
            if neutral.height
            else np.zeros(0)
        )

        def blend(prior: float, values: np.ndarray) -> float:
            if values.size == 0:
                return prior
            n = float(values.size)
            return (prior_stops * prior + n * float(np.median(values))) / (prior_stops + n)

        counts = {"neutralised": int(ratio.size)}
        factors = dict(self.kind_factors)
        if self.kind_factors and "neutral_kind" in neutral.columns:
            kinds = neutral["neutral_kind"].to_numpy()
            for kind, prior in self.kind_factors.items():
                mask = kinds == kind
                factors[kind] = blend(prior, ratio[mask])
                counts[kind] = int(mask.sum())
        return replace(
            self,
            neutral_factor=blend(self.neutral_factor, ratio),
            kind_factors=factors,
            circuits=dict(self.circuits),
            bounds={c: dict(b) for c, b in self.bounds.items()},
            season_update={
                "prior_stops": prior_stops,
                "stops": counts,
                "prior": {"neutralised": self.neutral_factor, **self.kind_factors},
            },
        )

    def factor(self, kind: str | None) -> float:
        """Fraction of the green loss a stop costs under a neutralisation of ``kind``."""
        return self.kind_factors.get(kind or "", self.neutral_factor)

    def _green(self, circuits: Sequence[str]) -> np.ndarray:
        return np.array([self.circuits.get(c, self.global_green) for c in circuits])

    def predict(self, stops: pl.DataFrame) -> np.ndarray:
        """Expected loss (s) of each row (``circuit_id``, ``condition``)."""
        green = self._green(stops["circuit_id"].to_list())
        neutral = (stops["condition"] == "neutralised").to_numpy()
        if self.kind_factors and "neutral_kind" in stops.columns:
            factors = np.array([self.factor(k) for k in stops["neutral_kind"].to_list()])
        else:
            factors = np.full(stops.height, self.neutral_factor)
        return np.where(neutral, green * factors, green)

    def fit(self, stops: pl.DataFrame) -> None:
        """Fit estimates, then interval bounds from leave-one-season-out residuals."""
        seasons = sorted(set(stops["season"].to_list()))
        residuals = []
        if len(seasons) > 1:
            for season in seasons:
                inner = PitLossModel(self.kind, self.recency, self.shrinkage, self.split)
                inner._point_fit(stops.filter(pl.col("season") != season))
                held = stops.filter(pl.col("season") == season)
                residuals.append(held.with_columns(residual=pl.col("loss") - inner.predict(held)))
        self._point_fit(stops)
        pool = (
            pl.concat(residuals)
            if residuals
            else stops.with_columns(residual=pl.col("loss") - self.predict(stops))
        )
        self.bounds = {}
        for condition in CONDITIONS:
            values = pool.filter(pl.col("condition") == condition)["residual"].to_numpy()
            if values.size == 0:
                values = pool["residual"].to_numpy()
            self.bounds[condition] = {
                str(lv): (
                    conformal_quantile(values, (1 - lv) / 2),
                    conformal_quantile(values, 1 - (1 - lv) / 2),
                )
                for lv in LEVELS
            }

    def score(self, stops: pl.DataFrame) -> pl.DataFrame:
        """Rows with ``pred``, ``error`` and interval columns."""
        out = stops.with_columns(pred=pl.Series(self.predict(stops))).with_columns(
            error=pl.col("loss") - pl.col("pred")
        )
        for lv in LEVELS:
            key = str(lv)
            low = {c: b[key][0] for c, b in self.bounds.items()}
            high = {c: b[key][1] for c, b in self.bounds.items()}
            out = out.with_columns(
                (pl.col("pred") + pl.col("condition").replace_strict(low)).alias(f"low_{key}"),
                (pl.col("pred") + pl.col("condition").replace_strict(high)).alias(f"high_{key}"),
            )
        return out

    def pit_loss(
        self, circuit_id: str, neutralised: bool, kind: str | None = None
    ) -> PitLossEstimate:
        """Expected loss and intervals for one stop (``kind``: ``safety_car`` or ``vsc``)."""
        condition = "neutralised" if neutralised else "green"
        green = self.circuits.get(circuit_id, self.global_green)
        mean = green * (self.factor(kind) if neutralised else 1.0)
        return PitLossEstimate(
            mean_s=mean,
            intervals={
                float(lv): (mean + b[0], mean + b[1]) for lv, b in self.bounds[condition].items()
            },
            circuit_known=circuit_id in self.circuits,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "recency": self.recency,
            "shrinkage": self.shrinkage,
            "split": self.split,
            "global_green": self.global_green,
            "neutral_factor": self.neutral_factor,
            "kind_factors": self.kind_factors,
            "season_update": self.season_update,
            "circuits": self.circuits,
            "bounds": {c: {k: list(v) for k, v in b.items()} for c, b in self.bounds.items()},
            "trained_through": self.trained_through,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PitLossModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            recency=float(data["recency"]),
            shrinkage=float(data["shrinkage"]),
            split=bool(data.get("split", False)),
            global_green=float(data["global_green"]),
            neutral_factor=float(data["neutral_factor"]),
            kind_factors={str(k): float(v) for k, v in data.get("kind_factors", {}).items()},
            season_update=dict(data.get("season_update", {})),
            circuits={str(k): float(v) for k, v in data["circuits"].items()},
            bounds={
                c: {k: (float(v[0]), float(v[1])) for k, v in b.items()}
                for c, b in data["bounds"].items()
            },
            trained_through=int(data["trained_through"]),
        )


def pit_metrics(scored: pl.DataFrame, known_circuits: Sequence[str]) -> list[dict[str, Any]]:
    """MAE, bias and coverage overall, per condition and for unseen circuits."""
    groups = {
        "all": pl.lit(True),
        "green": pl.col("condition") == "green",
        "neutralised": pl.col("condition") == "neutralised",
        "unseen_circuit": ~pl.col("circuit_id").is_in(list(known_circuits)),
    }
    rows = []
    for name, condition in groups.items():
        subset = scored.filter(condition)
        if subset.height == 0:
            continue
        errors = subset["error"].to_numpy()
        row: dict[str, Any] = {
            "group": name,
            "n": subset.height,
            "mae": round(float(np.mean(np.abs(errors))), 4),
            "median_abs_error": round(float(np.median(np.abs(errors))), 4),
            "bias": round(float(np.mean(errors)), 4),
        }
        for lv in LEVELS:
            inside = (subset["loss"] >= subset[f"low_{lv}"]) & (
                subset["loss"] <= subset[f"high_{lv}"]
            )
            row[f"coverage_{lv}"] = round(float(np.mean(inside.to_numpy())), 4)
        rows.append(row)
    return rows


def evaluate_pit_loss(
    stops: pl.DataFrame, test_seasons: Sequence[int], spec: Mapping[str, Any]
) -> dict[str, Any]:
    """Forward test on ``test_seasons`` and leave-one-season-out, for one specification.

    Either part is empty when it cannot be run (no test seasons; a single season).
    """
    train = stops.filter(~pl.col("season").is_in(list(test_seasons)))
    test = stops.filter(pl.col("season").is_in(list(test_seasons)))
    forward: list[dict[str, Any]] = []
    if test.height and train.height:
        model = PitLossModel(**spec)
        model.fit(train)
        forward = pit_metrics(model.score(test), train["circuit_id"].unique().to_list())
    seasons = sorted(set(stops["season"].to_list()))
    if len(seasons) < 2:
        return {"forward": forward, "leave_one_season_out": []}
    parts = []
    for season in seasons:
        others = stops.filter(pl.col("season") != season)
        inner = PitLossModel(**spec)
        inner.fit(others)
        parts.append(inner.score(stops.filter(pl.col("season") == season)))
    loso = pl.concat(parts)
    # Circuits not seen in other seasons are scored by the fallback.
    seen = {
        c
        for c, n in stops.group_by("circuit_id").agg(pl.col("season").n_unique()).iter_rows()
        if n > 1
    }
    return {
        "forward": forward,
        "leave_one_season_out": pit_metrics(loso, sorted(seen)),
    }


def lane_spread(pits: pl.DataFrame) -> tuple[float, float]:
    """10 % and 90 % quantiles of a stop's pit-lane time around its race's median.

    The stop-to-stop part of the pit loss (decision W2): the race-wide level is
    shared by every car, and in-lap and out-lap traffic is simulated separately.
    Stops on lap 1 and lane times of :data:`MAX_LANE_S` or more are left out.
    """
    lanes = pits.filter(
        pl.col("lane_s").is_not_null() & (pl.col("lane_s") < MAX_LANE_S) & (pl.col("lap") > 1)
    ).with_columns(dev=pl.col("lane_s") - pl.col("lane_s").median().over("session_id"))
    if lanes.height < 20:
        raise ValueError("too few timed pit-lane passages to measure their spread")
    low, high = np.quantile(lanes["dev"].to_numpy(), [0.1, 0.9])
    return float(low), float(high)


__all__ = [
    "CONDITIONS",
    "MAX_LANE_S",
    "PitLossModel",
    "evaluate_pit_loss",
    "lane_spread",
    "pit_metrics",
    "stop_losses",
    "weighted_median",
]
