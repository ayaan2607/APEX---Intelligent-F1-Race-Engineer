"""Evaluation, selection and training of the pace model (M02), and its user interface.

Protocol (fixed before results were seen, decision P2):

1. Selection: race-grouped cross-validation on the selection seasons. Each outer
   fold calibrates the predictive distribution on inner race-grouped folds of its
   training races and is scored on its held-out races. The candidate with the
   lowest MAE wins; boosted trees must beat the best linear model by
   ``boost_margin``.
2. Forward test: fitted and calibrated on the selection seasons, scored once on the
   test seasons.
3. Unseen circuits: leave-one-circuit-out over all seasons.

The same splits score the pace advantage between a car and the car ahead
(:func:`advantage_pairs`).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from apex.models.calibration import (
    LEVELS,
    NormalisedQuantiles,
    calibration_metrics,
    conformal_quantile,
    quantile_column,
    reliability,
)
from apex.models.pace import NextLapModel, pace_model_from_spec
from apex.models.pace_data import scale_design
from apex.models.protocols import PaceAdvantage, PaceForecast, PaceQuery, PastLap
from apex.models.tyre import canonical_sha256, spec_label
from apex.models.validation import grouped_folds

MODEL_NAME = "pace"
BASELINES: tuple[dict[str, Any], ...] = (
    {"model": "persistence"},
    {"model": "tyre_persistence", "race_window": 3},
)
CANDIDATES: tuple[dict[str, Any], ...] = (
    {"model": "linear", "race_window": 3},
    {"model": "linear", "race_window": 5},
    {"model": "boosted", "race_window": 3},
)
ADVANTAGE_LAPS = 5
ADVANTAGE_SPAN = 8
ADVANTAGE_LEVELS = (0.8, 0.95)

Log = Callable[[str], None]


@dataclass(frozen=True)
class PaceConfig:
    """Evaluation and training settings."""

    selection_seasons: tuple[int, ...] = (2023, 2024)
    test_seasons: tuple[int, ...] = (2025,)
    folds: int = 5
    inner_folds: int = 4
    boost_margin: float = 0.01
    candidates: tuple[dict[str, Any], ...] = CANDIDATES
    seed: int = 7

    @property
    def seasons(self) -> tuple[int, ...]:
        """All seasons used."""
        return tuple(sorted({*self.selection_seasons, *self.test_seasons}))

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "selection_seasons": list(self.selection_seasons),
            "test_seasons": list(self.test_seasons),
            "folds": self.folds,
            "inner_folds": self.inner_folds,
            "boost_margin": self.boost_margin,
            "candidates": [dict(c) for c in self.candidates],
            "seed": self.seed,
        }

    def sha256(self) -> str:
        """Hash of the settings."""
        return canonical_sha256(self.to_dict())


def subgroups() -> dict[str, pl.Expr]:
    """Subgroups reported for accuracy and calibration."""
    neutral = ~pl.col("last_lap_green").fill_null(True)
    return {
        "traffic_under_1s": pl.col("traffic_1s"),
        "clean_air": ~(pl.col("traffic_1s") | pl.col("traffic_2s") | pl.col("traffic_3s")),
        "first_lap_of_stint": pl.col("stint_n") == 0,
        "after_neutralisation": neutral,
        "laps_2_10": pl.col("lap") <= 10,
        "laps_11_40": (pl.col("lap") > 10) & (pl.col("lap") <= 40),
        "laps_41_plus": pl.col("lap") > 40,
    }


def _fit(spec: Mapping[str, Any], laps: pl.DataFrame, seed: int) -> NextLapModel:
    model = pace_model_from_spec(spec, seed)
    model.fit(laps)
    return model


def _default_spread(scored: pl.DataFrame) -> float:
    value = scored["spread"].drop_nulls().drop_nans().median()
    return float(value) if isinstance(value, (int, float)) else 1.0


@dataclass
class Calibrated:
    """A fitted model with its predictive distribution."""

    model: NextLapModel
    quantiles: NormalisedQuantiles
    default_spread: float

    def score(self, laps: pl.DataFrame) -> pl.DataFrame:
        """Scored rows with the scale and quantile columns."""
        scored = self.model.score(laps)
        return self.quantiles.apply(scored, scale_design(scored, self.default_spread))


def fit_calibrated(
    spec: Mapping[str, Any],
    train: pl.DataFrame,
    inner_folds: int,
    seed: int,
    by: str = "session_id",
) -> Calibrated:
    """Fit on ``train`` and calibrate on inner folds of it, grouped by ``by`` (a race)."""
    parts = []
    for held in grouped_folds(train[by].to_list(), inner_folds):
        mask = pl.col(by).is_in(held)
        parts.append(_fit(spec, train.filter(~mask), seed).score(train.filter(mask)))
    oof = pl.concat(parts)
    spread = _default_spread(oof)
    quantiles = NormalisedQuantiles.calibrate(
        oof["error"].to_numpy(), scale_design(oof, spread), LEVELS
    )
    return Calibrated(_fit(spec, train, seed), quantiles, spread)


def cross_validate(
    spec: Mapping[str, Any],
    laps: pl.DataFrame,
    folds: int,
    inner_folds: int,
    seed: int,
    by: str = "session_id",
    inner_by: str = "session_id",
) -> pl.DataFrame:
    """Grouped cross-validation with nested calibration; scored rows of every fold.

    ``by`` groups the outer folds, ``inner_by`` the calibration folds inside each.
    """
    parts = []
    for i, held in enumerate(grouped_folds(laps[by].to_list(), folds)):
        mask = pl.col(by).is_in(held)
        calibrated = fit_calibrated(spec, laps.filter(~mask), inner_folds, seed, inner_by)
        parts.append(calibrated.score(laps.filter(mask)).with_columns(fold=pl.lit(i)))
    return pl.concat(parts)


def _table(frame: pl.DataFrame) -> list[dict[str, Any]]:
    return [
        {k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}
        for row in frame.iter_rows(named=True)
    ]


def metrics_table(scored: pl.DataFrame) -> list[dict[str, Any]]:
    """Accuracy and calibration overall and per subgroup, as plain rows."""
    return _table(calibration_metrics(scored, subgroups()))


def overall_mae(table: Sequence[Mapping[str, Any]]) -> float:
    """MAE of the ``all`` row."""
    return float(next(r["mae"] for r in table if r["group"] == "all"))


def choose(selection: Mapping[str, Sequence[Mapping[str, Any]]], margin: float) -> str:
    """Lowest-MAE candidate; boosted trees must beat the best linear by ``margin``."""
    linear = {k: v for k, v in selection.items() if k.startswith("linear")}
    boosted = {k: v for k, v in selection.items() if k.startswith("boosted")}
    if not linear:
        raise ValueError("no linear candidate to choose from")
    best_linear = min(sorted(linear), key=lambda k: overall_mae(linear[k]))
    if not boosted:
        return best_linear
    best_boosted = min(sorted(boosted), key=lambda k: overall_mae(boosted[k]))
    if overall_mae(boosted[best_boosted]) <= (1.0 - margin) * overall_mae(linear[best_linear]):
        return best_boosted
    return best_linear


def advantage_pairs(scored: pl.DataFrame) -> pl.DataFrame:
    """Each car and the car ahead at the same lap: predicted and realised advantage.

    Corrected pace is ``r = y - m`` (lap time minus the tyre model's value). The
    prediction for a car is its history median ``r_race``; the baseline is the
    previous lap's ``r`` alone. The realised value is the mean ``r`` over this lap
    and the car's next clean laps (:data:`ADVANTAGE_LAPS` in total, spanning at
    most :data:`ADVANTAGE_SPAN` race laps). Only pairs where both cars have all of
    these are kept.

    Returns:
        ``session_id``, ``lap``, ``driver_id``, ``ahead_id``, ``predicted``,
        ``baseline``, ``realised``, ``error`` (realised - predicted) and
        ``baseline_error``.
    """
    n = ADVANTAGE_LAPS
    future = (
        scored.sort("group", "lap")
        .with_columns(
            realised=pl.col("r").reverse().rolling_mean(n, min_samples=n).reverse().over("group"),
            span=(pl.col("lap").shift(-(n - 1)) - pl.col("lap")).over("group"),
        )
        .filter(
            pl.col("realised").is_not_null()
            & (pl.col("span") <= ADVANTAGE_SPAN)
            & pl.col("last_r").is_not_null()
            & pl.col("order_at_line").is_not_null()
        )
        .select(
            "session_id",
            "lap",
            "driver_id",
            "order_at_line",
            pace=pl.col("r_race"),
            last=pl.col("last_r"),
            realised=pl.col("realised"),
        )
    )
    ahead = future.select(
        "session_id",
        "lap",
        pl.col("driver_id").alias("ahead_id"),
        (pl.col("order_at_line") + 1).alias("order_at_line"),
        pl.col("pace").alias("pace_b"),
        pl.col("last").alias("last_b"),
        pl.col("realised").alias("realised_b"),
    )
    return (
        future.join(ahead, on=["session_id", "lap", "order_at_line"], how="inner")
        .select(
            "session_id",
            "lap",
            "driver_id",
            "ahead_id",
            predicted=pl.col("pace") - pl.col("pace_b"),
            baseline=pl.col("last") - pl.col("last_b"),
            realised=pl.col("realised") - pl.col("realised_b"),
        )
        .with_columns(
            error=pl.col("realised") - pl.col("predicted"),
            baseline_error=pl.col("realised") - pl.col("baseline"),
        )
        .sort("session_id", "lap", "driver_id")
    )


@dataclass
class AdvantageIntervals:
    """Conformal bounds of the advantage error, per level."""

    bounds: dict[float, tuple[float, float]] = field(default_factory=dict)
    count: int = 0

    @classmethod
    def calibrate(cls, pairs: pl.DataFrame) -> AdvantageIntervals:
        """Bounds from out-of-sample pair errors."""
        errors = pairs["error"].to_numpy()
        if errors.size == 0:
            return cls()
        bounds = {}
        for level in ADVANTAGE_LEVELS:
            tail = (1.0 - level) / 2.0
            bounds[level] = (
                conformal_quantile(errors, tail),
                conformal_quantile(errors, 1.0 - tail),
            )
        return cls(bounds, int(errors.size))

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {"bounds": {str(k): list(v) for k, v in self.bounds.items()}, "count": self.count}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AdvantageIntervals:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            {float(k): (float(v[0]), float(v[1])) for k, v in data["bounds"].items()},
            int(data["count"]),
        )


def advantage_metrics(pairs: pl.DataFrame, intervals: AdvantageIntervals) -> dict[str, Any]:
    """MAE of the model and the last-lap baseline, bias, and interval coverage."""
    if pairs.height == 0:
        return {"n": 0}
    out: dict[str, Any] = {
        "n": pairs.height,
        "mae": float(np.mean(np.abs(pairs["error"].to_numpy()))),
        "baseline_mae": float(np.mean(np.abs(pairs["baseline_error"].to_numpy()))),
        "bias": float(np.mean(pairs["error"].to_numpy())),
    }
    for level, (low, high) in intervals.bounds.items():
        inside = (pairs["error"] >= low) & (pairs["error"] <= high)
        out[f"coverage_{level}"] = float(np.mean(inside.to_numpy()))
        out[f"width_{level}"] = high - low
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in out.items()}


@dataclass
class Evaluation:
    """Evaluation report and the scored frames the anomaly detector reuses."""

    report: dict[str, Any]
    selection_scored: pl.DataFrame
    forward_scored: pl.DataFrame
    forward_model: Calibrated
    test_laps: pl.DataFrame


def evaluate(laps: pl.DataFrame, config: PaceConfig, log: Log = print) -> Evaluation:
    """Selection, forward test and unseen-circuit test (see the module docstring)."""
    import time

    started = time.perf_counter()
    selection = laps.filter(pl.col("season").is_in(config.selection_seasons))
    test = laps.filter(pl.col("season").is_in(config.test_seasons))
    if selection.height == 0 or test.height == 0:
        raise ValueError("no laps in the selection or test seasons")

    tables: dict[str, list[dict[str, Any]]] = {}
    scored_by_label: dict[str, pl.DataFrame] = {}
    for spec in (*BASELINES, *config.candidates):
        label = spec_label(spec)
        log(f"cross-validating {label}")
        scored = cross_validate(spec, selection, config.folds, config.inner_folds, config.seed)
        tables[label] = metrics_table(scored)
        scored_by_label[label] = scored
    candidate_labels = [spec_label(s) for s in config.candidates]
    chosen = choose({k: tables[k] for k in candidate_labels}, config.boost_margin)
    chosen_spec = next(s for s in config.candidates if spec_label(s) == chosen)
    log(f"chosen {chosen}")

    forward: dict[str, list[dict[str, Any]]] = {}
    unseen: dict[str, list[dict[str, Any]]] = {}
    forward_scored = pl.DataFrame()
    forward_model: Calibrated | None = None
    for spec in (*BASELINES, chosen_spec):
        label = spec_label(spec)
        log(f"forward test {label}")
        calibrated = fit_calibrated(spec, selection, config.inner_folds, config.seed)
        scored = calibrated.score(test)
        forward[label] = metrics_table(scored)
        if label == chosen:
            forward_scored, forward_model = scored, calibrated
        log(f"unseen circuits {label}")
        circuits = laps["circuit_id"].n_unique()
        unseen[label] = metrics_table(
            cross_validate(spec, laps, circuits, config.inner_folds, config.seed, by="circuit_id")
        )

    selection_pairs = advantage_pairs(scored_by_label[chosen])
    advantage_bounds = AdvantageIntervals.calibrate(selection_pairs)
    advantage = {
        "selection": advantage_metrics(selection_pairs, advantage_bounds),
        "forward": advantage_metrics(advantage_pairs(forward_scored), advantage_bounds),
    }
    report = {
        "config": config.to_dict(),
        "config_sha256": config.sha256(),
        "data": {
            "laps": laps.height,
            "races": laps["session_id"].n_unique(),
            "circuits": laps["circuit_id"].n_unique(),
            "selection_laps": selection.height,
            "test_laps": test.height,
            "scored_selection_laps": scored_by_label[chosen].height,
            "scored_test_laps": forward_scored.height,
        },
        "selection": tables,
        "chosen": chosen,
        "chosen_spec": chosen_spec,
        "forward": forward,
        "unseen_circuits": unseen,
        "reliability_forward": reliability(forward_scored),
        "advantage": advantage,
        "seconds": round(time.perf_counter() - started, 1),
    }
    assert forward_model is not None
    return Evaluation(report, scored_by_label[chosen], forward_scored, forward_model, test)


@dataclass
class PacePredictor:
    """The trained pace model behind the :class:`~apex.models.protocols.PaceModel` protocol."""

    calibrated: Calibrated
    advantage: AdvantageIntervals
    trained_on: dict[str, Any] = field(default_factory=dict)
    name: str = MODEL_NAME
    version: int | None = None

    @staticmethod
    def _rows(
        circuit_id: str, history: Sequence[PastLap], target: PaceQuery | None
    ) -> list[dict[str, Any]]:
        rows = []
        for past in history:
            rows.append(
                {
                    "lap": past.lap,
                    "compound": past.compound,
                    "age": float(past.tyre_age_laps),
                    "stint_number": past.stint_number,
                    "stint_lap": past.stint_lap,
                    "track_temp_c": float(past.track_temp_c),
                    "traffic_1s": past.traffic_1s,
                    "traffic_2s": past.traffic_2s,
                    "traffic_3s": past.traffic_3s,
                    "last_lap_green": None,
                    "y": float(past.lap_time_s),
                }
            )
        if target is not None:
            rows.append(
                {
                    "lap": target.lap,
                    "compound": target.compound,
                    "age": float(target.tyre_age_laps),
                    "stint_number": target.stint_number,
                    "stint_lap": target.stint_lap,
                    "track_temp_c": float(target.track_temp_c),
                    "traffic_1s": target.traffic_1s,
                    "traffic_2s": target.traffic_2s,
                    "traffic_3s": target.traffic_3s,
                    "last_lap_green": target.last_lap_green,
                    "y": math.nan,
                }
            )
        for row in rows:
            row.update(
                session_id="query",
                driver_id="car",
                circuit_id=circuit_id,
                season=0,
                group="query/car",
                stint=f"query/car/{row['stint_number']}",
                order_at_line=None,
            )
        return rows

    def _frame(self, rows: list[dict[str, Any]]) -> pl.DataFrame:
        schema = {
            "session_id": pl.String,
            "season": pl.Int64,
            "circuit_id": pl.String,
            "driver_id": pl.String,
            "group": pl.String,
            "stint": pl.String,
            "lap": pl.Int64,
            "compound": pl.String,
            "age": pl.Float64,
            "stint_number": pl.Int64,
            "stint_lap": pl.Int64,
            "track_temp_c": pl.Float64,
            "traffic_1s": pl.Boolean,
            "traffic_2s": pl.Boolean,
            "traffic_3s": pl.Boolean,
            "last_lap_green": pl.Boolean,
            "order_at_line": pl.Int64,
            "y": pl.Float64,
        }
        return pl.DataFrame(rows, schema=schema)

    def next_lap(self, query: PaceQuery) -> PaceForecast:
        """Predictive distribution of the next lap time (assuming green running).

        Raises:
            ValueError: Without any clean lap in the history, or if a history lap
                is not before the predicted lap.
        """
        if not query.history:
            raise ValueError("at least one earlier clean lap is needed")
        if max(p.lap for p in query.history) >= query.lap:
            raise ValueError("history laps must come before the predicted lap")
        frame = self._frame(self._rows(query.circuit_id, query.history, query))
        scored = self.calibrated.score(frame).filter(pl.col("lap") == query.lap)
        row = scored.row(0, named=True)
        return PaceForecast(
            median_s=float(row["pred"]),
            quantiles={lv: float(row[quantile_column(lv)]) for lv in LEVELS},
            history_laps=len(query.history),
        )

    def corrected_pace(self, circuit_id: str, history: Sequence[PastLap]) -> float | None:
        """Median corrected pace (``y - m``) of the last laps, as the model uses it."""
        if not history:
            return None
        model = self.calibrated.model
        frame = self._frame(self._rows(circuit_id, history, None))
        m = model.tyre.relative(frame) if model.tyre is not None else np.zeros(frame.height)
        corrected = frame["y"].to_numpy() - m
        return float(np.median(corrected[-model.race_window :]))

    def pace_advantage(
        self, circuit_id: str, history_a: Sequence[PastLap], history_b: Sequence[PastLap]
    ) -> PaceAdvantage | None:
        """Corrected pace of A minus B over the next laps, with intervals."""
        a = self.corrected_pace(circuit_id, history_a)
        b = self.corrected_pace(circuit_id, history_b)
        if a is None or b is None:
            return None
        mean = a - b
        return PaceAdvantage(
            mean_s=mean,
            intervals={
                lv: (mean + lo, mean + hi) for lv, (lo, hi) in self.advantage.bounds.items()
            },
            laps_a=len(history_a),
            laps_b=len(history_b),
        )

    def save(self, directory: Path) -> Path:
        """Write ``model.json`` (and ``booster.joblib`` for boosted trees)."""
        directory.mkdir(parents=True, exist_ok=True)
        model = self.calibrated.model
        if model.booster is not None:
            import joblib

            joblib.dump(model.booster, directory / "booster.joblib")
        payload = {
            "name": self.name,
            "model": model.to_dict(),
            "quantiles": self.calibrated.quantiles.to_dict(),
            "default_spread": self.calibrated.default_spread,
            "advantage": self.advantage.to_dict(),
            "trained_on": self.trained_on,
        }
        path = directory / "model.json"
        path.write_text(json.dumps(payload, sort_keys=True, indent=1) + "\n", encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path, version: int | None = None) -> PacePredictor:
        """Read what :meth:`save` wrote."""
        data = json.loads(path.read_text(encoding="utf-8"))
        booster = None
        if data["model"]["kind"] == "boosted":
            import joblib

            booster = joblib.load(path.parent / "booster.joblib")
        calibrated = Calibrated(
            NextLapModel.from_dict(data["model"], booster),
            NormalisedQuantiles.from_dict(data["quantiles"]),
            float(data["default_spread"]),
        )
        return cls(
            calibrated=calibrated,
            advantage=AdvantageIntervals.from_dict(data["advantage"]),
            trained_on=dict(data["trained_on"]),
            name=str(data["name"]),
            version=version,
        )


def train_final(
    laps: pl.DataFrame, spec: Mapping[str, Any], config: PaceConfig, by: str = "session_id"
) -> tuple[PacePredictor, pl.DataFrame]:
    """Fit on all seasons, calibrated on race-grouped folds of them.

    Args:
        laps: Prepared pace laps.
        spec: The model to fit.
        config: Settings (folds, seed, seasons).
        by: Column that groups the folds; copies of one race must share it.

    Returns:
        The predictor and its out-of-fold scored rows (for the anomaly detector).
    """
    calibrated = fit_calibrated(spec, laps, config.inner_folds, config.seed, by)
    oof = cross_validate(spec, laps, config.inner_folds, config.inner_folds, config.seed, by, by)
    predictor = PacePredictor(
        calibrated=calibrated,
        advantage=AdvantageIntervals.calibrate(advantage_pairs(oof)),
        trained_on={
            "seasons": list(config.seasons),
            "laps": laps.height,
            "races": laps["session_id"].n_unique(),
        },
    )
    return predictor, oof


__all__ = [
    "ADVANTAGE_LAPS",
    "BASELINES",
    "CANDIDATES",
    "MODEL_NAME",
    "AdvantageIntervals",
    "Calibrated",
    "Evaluation",
    "PaceConfig",
    "PacePredictor",
    "advantage_metrics",
    "advantage_pairs",
    "choose",
    "cross_validate",
    "evaluate",
    "fit_calibrated",
    "metrics_table",
    "overall_mae",
    "subgroups",
    "train_final",
]
