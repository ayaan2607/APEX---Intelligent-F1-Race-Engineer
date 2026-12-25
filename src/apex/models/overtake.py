"""Overtaking probability (auxiliary model for the simulator).

Unit (decision A3): a car and the car directly ahead of it in the running order,
on the same lap, within :data:`MAX_GAP_S` at the line when lap ``L`` starts, where
lap ``L`` is clean for both (green throughout, neither pits, dry race). Outcome:
the car is ahead of that car when lap ``L`` ends (the order at the next line).

Inputs, all known when lap ``L`` starts:

* the gap, and whether DRS is available (gap below 1 s, lap 3 or later, not in the
  first two laps after a neutralisation);
* the expected pace difference on lap ``L``: the difference of the two cars'
  corrected pace over their last clean laps (``r_race`` of the pace data) plus the
  difference of the tyre model's value for lap ``L`` (compound, tyre age, traffic);
* the circuit, as an empirical-Bayes offset (``circuit_prior`` pseudo-passes);
* with ``freshness`` (Milestone 38): by how many laps the car's tyres are fresher, or older,
  than those of the car ahead, two terms. An unknown age counts as no difference.

The tyre component is refitted inside every training split. Models: ``circuit``
(the circuit's shrunk pass rate, the baseline) and ``logistic``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl
from sklearn.metrics import average_precision_score, roc_auc_score

from apex.models.pace import NextLapModel
from apex.models.pace_data import with_history
from apex.models.protocols import PassCurve, PassQuery
from apex.models.safety_car import logistic_fit, probability_metrics, reliability_bins
from apex.models.validation import grouped_folds

MAX_GAP_S = 3.0
DRS_GAP_S = 1.0
DRS_FROM_LAP = 3
RESTART_LAPS = 2
PACE_CLIP_S = 3.0
TERMS = ("constant", "gap", "drs", "pace_diff", "tyre_diff", "pace_missing", "close")
FRESHNESS_TERMS = ("fresher", "older")
CLOSE_GAP_S = 0.5
AGE_CLIP = 30.0
"""Largest difference in tyre age that counts, in laps."""
FRESHNESS = False
"""Whether models fitted for the simulator know the tyre ages (Milestone 38)."""
CALIBRATION_BINS = 10


def race_status(features: pl.DataFrame) -> pl.DataFrame:
    """Laps since the last lap that started neutralised, per race lap.

    Returns:
        ``session_id, lap, laps_since_neutral`` (999 before any neutralisation).
    """
    status = (
        features.filter(pl.col("order_at_line") == 1)
        .select("session_id", "lap", "track_status")
        .unique(["session_id", "lap"])
        .sort("session_id", "lap")
    )
    return (
        status.with_columns(
            last=pl.when(pl.col("track_status") != "green")
            .then(pl.col("lap"))
            .otherwise(None)
            .forward_fill()
            .over("session_id", order_by="lap")
        )
        .with_columns(
            laps_since_neutral=(pl.col("lap") - pl.col("last")).fill_null(999).cast(pl.Int64)
        )
        .select("session_id", "lap", "laps_since_neutral")
    )


def battle_pairs(prepared: pl.DataFrame, features: pl.DataFrame) -> pl.DataFrame:
    """Pairs of a car and the car ahead, with inputs and the outcome.

    Args:
        prepared: Clean dry race laps after :meth:`NextLapModel.prepare` of a
            ``tyre_persistence`` model (columns ``m`` and ``r_race``), *including*
            rows without history (pass the model's unfiltered frame).
        features: Race rows of the lap feature store for the same seasons.

    Returns:
        ``session_id, circuit_id, season, lap, driver_id, ahead_id, gap, drs,
        pace_diff, tyre_diff, pace_missing, laps_fresher, passed``.
    """
    order = features.select(
        "session_id",
        "driver_id",
        pl.col("lap").cast(pl.Int64),
        pl.col("order_at_line").cast(pl.Int64),
        "laps_down_at_line",
        "interval_to_ahead_at_line_ms",
        pl.col("tyre_age_laps").cast(pl.Float64).alias("age"),
    )
    cars = prepared.select(
        "session_id", "circuit_id", "season", "driver_id", "lap", "m", "r_race"
    ).join(order, on=["session_id", "driver_id", "lap"], how="inner")
    ahead = cars.select(
        "session_id",
        "lap",
        (pl.col("order_at_line") + 1).alias("order_at_line"),
        pl.col("driver_id").alias("ahead_id"),
        pl.col("m").alias("m_ahead"),
        pl.col("r_race").alias("r_ahead"),
        pl.col("laps_down_at_line").alias("laps_down_ahead"),
        pl.col("age").alias("age_ahead"),
    )
    pairs = cars.join(ahead, on=["session_id", "lap", "order_at_line"], how="inner").filter(
        (pl.col("laps_down_at_line") == pl.col("laps_down_ahead"))
        & pl.col("interval_to_ahead_at_line_ms").is_not_null()
        & (pl.col("interval_to_ahead_at_line_ms") <= MAX_GAP_S * 1000)
    )
    following = order.select(
        "session_id",
        "driver_id",
        (pl.col("lap") - 1).alias("lap"),
        pl.col("order_at_line").alias("next_order"),
    )
    pairs = (
        pairs.join(following, on=["session_id", "driver_id", "lap"], how="inner")
        .join(
            following.rename({"driver_id": "ahead_id", "next_order": "next_order_ahead"}),
            on=["session_id", "ahead_id", "lap"],
            how="inner",
        )
        .join(race_status(features), on=["session_id", "lap"], how="left")
    )
    gap = pl.col("interval_to_ahead_at_line_ms") / 1000.0
    pace = pl.col("r_race") - pl.col("r_ahead")
    return pairs.select(
        "session_id",
        "circuit_id",
        "season",
        "lap",
        "driver_id",
        "ahead_id",
        gap.alias("gap"),
        (
            (gap < DRS_GAP_S)
            & (pl.col("lap") >= DRS_FROM_LAP)
            & (pl.col("laps_since_neutral").fill_null(999) > RESTART_LAPS)
        ).alias("drs"),
        pace.clip(-PACE_CLIP_S, PACE_CLIP_S).fill_null(0.0).alias("pace_diff"),
        (pl.col("m") - pl.col("m_ahead")).clip(-PACE_CLIP_S, PACE_CLIP_S).alias("tyre_diff"),
        pace.is_null().alias("pace_missing"),
        (pl.col("age_ahead") - pl.col("age")).alias("laps_fresher"),
        (pl.col("next_order") < pl.col("next_order_ahead")).alias("passed"),
    ).sort("session_id", "lap", "driver_id")


def pair_design(pairs: pl.DataFrame) -> np.ndarray:
    """Design matrix in :data:`TERMS` order."""
    return np.column_stack(
        [
            np.ones(pairs.height),
            pairs["gap"].to_numpy().astype(float),
            pairs["drs"].to_numpy().astype(float),
            pairs["pace_diff"].to_numpy().astype(float),
            pairs["tyre_diff"].to_numpy().astype(float),
            pairs["pace_missing"].to_numpy().astype(float),
            np.maximum(0.0, CLOSE_GAP_S - pairs["gap"].to_numpy().astype(float)),
        ]
    )


def freshness_design(pairs: pl.DataFrame) -> np.ndarray:
    """Design matrix in :data:`FRESHNESS_TERMS` order, in tens of laps."""
    known = pairs["laps_fresher"].fill_null(0.0).to_numpy().astype(float)
    tens = np.clip(known, -AGE_CLIP, AGE_CLIP) / 10.0
    return np.column_stack([np.maximum(0.0, tens), np.maximum(0.0, -tens)])


@dataclass
class OvertakeModel:
    """Probability that a car passes the car ahead on the next lap.

    Attributes:
        kind: ``circuit`` (shrunk circuit rate) or ``logistic``.
        close: Include the ``close`` hinge (extra pass rate below 0.5 s).
        circuit_prior: Pseudo-passes in the circuit offset.
        l2: Ridge penalty on the logistic terms.
        freshness: Include the difference in tyre age (logistic kind only).
    """

    kind: str = "logistic"
    close: bool = True
    circuit_prior: float = 10.0
    l2: float = 1.0
    freshness: bool = False
    coef: list[float] = field(default_factory=list)
    circuits: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in ("circuit", "logistic"):
            raise ValueError(f"unknown overtaking model {self.kind!r}")

    def _x(self, pairs: pl.DataFrame) -> np.ndarray:
        if self.kind == "circuit":
            return pair_design(pairs)[:, :1]
        x = pair_design(pairs)[:, : len(TERMS) if self.close else len(TERMS) - 1]
        return np.column_stack([x, freshness_design(pairs)]) if self.freshness else x

    @property
    def terms(self) -> tuple[str, ...]:
        """Terms of the design used."""
        if self.kind == "circuit":
            return TERMS[:1]
        return (TERMS if self.close else TERMS[:-1]) + (FRESHNESS_TERMS if self.freshness else ())

    def _offset(self, pairs: pl.DataFrame) -> np.ndarray:
        return np.array([self.circuits.get(c, 0.0) for c in pairs["circuit_id"].to_list()])

    def fit(self, pairs: pl.DataFrame) -> None:
        """Fit the terms, the circuit offsets, then the terms again with the offsets."""
        y = pairs["passed"].to_numpy().astype(float)
        if y.sum() == 0:
            raise ValueError("no passes to fit on")
        x = self._x(pairs)
        coef = logistic_fit(x, y, np.zeros(len(y)), self.l2)
        p = 1.0 / (1.0 + np.exp(-(x @ coef)))
        per = (
            pairs.select("circuit_id")
            .with_columns(p=pl.Series(p), y=pl.Series(y))
            .group_by("circuit_id")
            .agg(observed=pl.col("y").sum(), expected=pl.col("p").sum())
        )
        self.circuits = {
            str(r["circuit_id"]): float(
                np.log((r["observed"] + self.circuit_prior) / (r["expected"] + self.circuit_prior))
            )
            for r in per.iter_rows(named=True)
        }
        self.coef = [float(c) for c in logistic_fit(x, y, self._offset(pairs), self.l2)]

    def predict(self, pairs: pl.DataFrame) -> np.ndarray:
        """Pass probability of each pair."""
        eta = self._x(pairs) @ np.array(self.coef) + self._offset(pairs)
        return np.asarray(1.0 / (1.0 + np.exp(-eta)), dtype=np.float64)

    def pass_probability(self, query: PassQuery) -> float:
        """Probability for one pair (see :class:`apex.models.protocols.PassQuery`)."""
        pace = query.pace_diff_s
        row = pl.DataFrame(
            {
                "circuit_id": [query.circuit_id],
                "gap": [query.gap_s],
                "drs": [
                    query.gap_s < DRS_GAP_S
                    and query.lap >= DRS_FROM_LAP
                    and query.laps_since_neutral > RESTART_LAPS
                ],
                "pace_diff": [
                    0.0 if pace is None else float(np.clip(pace, -PACE_CLIP_S, PACE_CLIP_S))
                ],
                "tyre_diff": [float(np.clip(query.tyre_diff_s, -PACE_CLIP_S, PACE_CLIP_S))],
                "pace_missing": [pace is None],
                "laps_fresher": [query.laps_fresher],
            },
            schema_overrides={"laps_fresher": pl.Float64},
        )
        return float(self.predict(row)[0])

    def pass_curve(self, circuit_id: str) -> PassCurve:
        """The model in closed form for one circuit (logistic kind only)."""
        if self.kind != "logistic":
            raise ValueError("only the logistic overtaking model has a pass curve")
        coef = dict(zip(self.terms, self.coef, strict=True))
        return PassCurve(
            constant=coef["constant"],
            circuit=self.circuits.get(circuit_id, 0.0),
            gap=coef["gap"],
            drs=coef["drs"],
            pace_diff=coef["pace_diff"],
            tyre_diff=coef["tyre_diff"],
            close=coef.get("close", 0.0),
            drs_gap_s=DRS_GAP_S,
            close_gap_s=CLOSE_GAP_S,
            clip_s=PACE_CLIP_S,
            drs_from_lap=DRS_FROM_LAP,
            restart_laps=RESTART_LAPS,
            max_gap_s=MAX_GAP_S,
            fresher=coef.get("fresher", 0.0),
            older=coef.get("older", 0.0),
            age_clip=AGE_CLIP,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "close": self.close,
            "circuit_prior": self.circuit_prior,
            "l2": self.l2,
            "freshness": self.freshness,
            "terms": list(self.terms),
            "coef": self.coef,
            "circuits": self.circuits,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OvertakeModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            close=bool(data["close"]),
            circuit_prior=float(data["circuit_prior"]),
            l2=float(data["l2"]),
            freshness=bool(data.get("freshness", False)),
            coef=[float(c) for c in data["coef"]],
            circuits={str(k): float(v) for k, v in data["circuits"].items()},
        )


def tyre_frame(laps: pl.DataFrame, train: pl.DataFrame) -> pl.DataFrame:
    """``laps`` with ``m`` and ``r_race`` from a tyre model fitted on ``train`` only."""
    model = NextLapModel(kind="tyre_persistence")
    model.fit(train)
    if model.tyre is None:  # pragma: no cover - fit always sets it
        raise ValueError("tyre model missing")
    m = model.tyre.relative(laps)
    frame = laps.with_columns(m=pl.Series(m)).with_columns(r=pl.col("y") - pl.col("m"))
    return with_history(frame, model.race_window)


def overtake_metrics(pairs: pl.DataFrame, p: np.ndarray) -> dict[str, Any]:
    """Probability metrics plus ranking quality (average precision, ROC AUC)."""
    y = pairs["passed"].to_numpy().astype(float)
    metrics: dict[str, Any] = probability_metrics(y, p)
    if 0 < y.sum() < len(y):
        metrics["average_precision"] = round(float(average_precision_score(y, p)), 4)
        metrics["roc_auc"] = round(float(roc_auc_score(y, p)), 4)
    return metrics


def subgroup_metrics(pairs: pl.DataFrame, p: np.ndarray) -> dict[str, Any]:
    """Metrics overall and for DRS range, 1-3 s, and clearly faster followers."""
    scored = pairs.with_columns(p=pl.Series(p))
    groups = {
        "all": pl.lit(True),
        "drs": pl.col("drs"),
        "gap_1_3s": pl.col("gap") >= DRS_GAP_S,
        "faster_by_0.5s": (pl.col("pace_diff") + pl.col("tyre_diff")) <= -0.5,
    }
    out = {}
    for name, condition in groups.items():
        subset = scored.filter(condition)
        if subset.height:
            out[name] = overtake_metrics(subset, subset["p"].to_numpy())
    return out


def _scored_split(
    train_laps: pl.DataFrame,
    test_laps: pl.DataFrame,
    features: pl.DataFrame,
    specs: Mapping[str, Mapping[str, Any]],
) -> pl.DataFrame:
    """Pairs of ``test_laps`` scored by every spec, everything fitted on ``train_laps``."""
    train_pairs = battle_pairs(tyre_frame(train_laps, train_laps), features)
    test_pairs = battle_pairs(tyre_frame(test_laps, train_laps), features)
    for name, spec in specs.items():
        model = OvertakeModel(**spec)
        model.fit(train_pairs)
        test_pairs = test_pairs.with_columns(pl.Series(f"p_{name}", model.predict(test_pairs)))
    return test_pairs


def _grouped(
    laps: pl.DataFrame,
    key: str,
    folds: int,
    features: pl.DataFrame,
    specs: Mapping[str, Mapping[str, Any]],
) -> pl.DataFrame:
    parts = []
    for held in grouped_folds(laps[key].unique().to_list(), folds):
        test = laps.filter(pl.col(key).is_in(held))
        parts.append(_scored_split(laps.filter(~pl.col(key).is_in(held)), test, features, specs))
    return pl.concat(parts)


def _summary(scored: pl.DataFrame, specs: Mapping[str, Any]) -> dict[str, Any]:
    return {name: subgroup_metrics(scored, scored[f"p_{name}"].to_numpy()) for name in specs}


def evaluate_overtake(
    laps: pl.DataFrame,
    features: pl.DataFrame,
    specs: Mapping[str, Mapping[str, Any]],
    selection: tuple[int, ...],
    test: tuple[int, ...],
    folds: int,
) -> dict[str, Any]:
    """Evaluate overtaking models.

    Race-grouped CV on ``selection``; the chosen spec and the baseline forward on
    ``test`` and on unseen circuits (leave one circuit out, all seasons). The spec
    with the lowest CV log loss among non-baseline specs is chosen; the baseline is
    the ``circuit`` kind.
    """
    selection_laps = laps.filter(pl.col("season").is_in(list(selection)))
    test_laps = laps.filter(pl.col("season").is_in(list(test)))
    cv = _grouped(selection_laps, "session_id", folds, features, specs)
    cv_summary = _summary(cv, specs)
    candidates = {n: s for n, s in specs.items() if s.get("kind") != "circuit"}
    chosen = min(candidates, key=lambda n: cv_summary[n]["all"]["log_loss"])
    baselines = {n: s for n, s in specs.items() if s.get("kind") == "circuit"}
    final = {**baselines, chosen: specs[chosen]}
    forward = _scored_split(selection_laps, test_laps, features, final)
    unseen = _grouped(laps, "circuit_id", laps["circuit_id"].n_unique(), features, final)
    p_forward = forward[f"p_{chosen}"].to_numpy()
    return {
        "data": {
            "selection_pairs": cv.height,
            "selection_passes": int(cv["passed"].sum()),
            "test_pairs": forward.height,
            "test_passes": int(forward["passed"].sum()),
        },
        "selection": cv_summary,
        "chosen": chosen,
        "chosen_spec": dict(specs[chosen]),
        "forward": _summary(forward, final),
        "unseen_circuits": _summary(unseen, final),
        "reliability_forward": reliability_bins(
            forward["passed"].to_numpy().astype(float), p_forward, CALIBRATION_BINS
        ),
    }


__all__ = [
    "FRESHNESS",
    "FRESHNESS_TERMS",
    "MAX_GAP_S",
    "TERMS",
    "OvertakeModel",
    "battle_pairs",
    "evaluate_overtake",
    "overtake_metrics",
    "pair_design",
    "race_status",
    "reliability_bins",
    "subgroup_metrics",
    "tyre_frame",
]
