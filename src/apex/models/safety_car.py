"""Safety-car and virtual-safety-car hazard (auxiliary model for the simulator).

Unit: one race lap that starts under green (decision A2). Event: race control
deploys a safety car (SC) or virtual safety car (VSC) on that lap, according to the
message's lap number. Laps that start under SC, VSC or red flag are not at risk;
deployments during them (a VSC turned into an SC) are counted but not modelled. Red
flags are counted only.

Inputs known when the lap starts: lap 1, race phase (lap / scheduled laps),
laps since the last neutralisation, rain at the circuit, and the circuit. The
scheduled distance is taken as the leader's final lap count, which equals the
scheduled distance unless the race was shortened.

Models: ``constant`` (one per-lap rate, the baseline) and ``logistic`` (a
discrete-time logistic hazard with an empirical-Bayes circuit offset: observed over
expected events at the circuit, each with ``circuit_prior`` pseudo-events). The share
of events that are full safety cars is estimated separately for lap 1 and later laps.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.domain.safety_car_messages import RED_FLAG, SC_DEPLOYED, VSC_DEPLOYED
from apex.models.protocols import DeploymentProbability, HazardQuery

RESTART_LAPS = 2
CHECKPOINTS = (0.0, 0.25, 0.5, 0.75)
CALIBRATION_BINS = 10
EPS = 1e-12
TERMS = ("constant", "lap_1", "phase", "phase_sq", "rain", "restart")


def deployments(messages: pl.DataFrame) -> pl.DataFrame:
    """SC, VSC and red-flag deployments: ``session_id, lap, kind``."""
    text = pl.col("message").str.strip_chars().str.to_uppercase()
    kind = (
        pl.when(text.str.contains(SC_DEPLOYED))
        .then(pl.lit("SC"))
        .when(text.str.contains(VSC_DEPLOYED))
        .then(pl.lit("VSC"))
        .when(
            ((pl.col("flag") == "RED") & (pl.col("scope") == "Track"))
            | text.str.contains(RED_FLAG)
        )
        .then(pl.lit("RED"))
    )
    return (
        messages.with_columns(kind=kind)
        .filter(pl.col("kind").is_not_null() & pl.col("lap_number").is_not_null())
        .select("session_id", pl.col("lap_number").alias("lap"), "kind")
        .unique()
        .sort("session_id", "lap", "kind")
    )


def hazard_laps(
    features: pl.DataFrame, laps: pl.DataFrame, messages: pl.DataFrame, weather: pl.DataFrame
) -> pl.DataFrame:
    """One row per race lap with the hazard inputs and outcome.

    Args:
        features: Race rows of the lap feature store (``track_status`` and ``rainfall``
            are known at the lap's start).
        laps: :func:`apex.models.aux_data.load_laps` for the same races.
        messages: :func:`apex.models.aux_data.load_race_control`.
        weather: :func:`apex.models.aux_data.load_weather` (lap 1's rain).

    Returns:
        ``session_id, circuit_id, season, lap, total_laps, phase, rain,
        laps_since_neutral, at_risk, event`` (``SC``, ``VSC`` or null) and ``red``.
    """
    leader = (
        features.filter(pl.col("order_at_line") == 1)
        .select(
            "session_id",
            "circuit_id",
            "season",
            "lap",
            "cutoff_utc",
            "track_status",
            pl.col("rainfall").fill_null(False).alias("rain"),
        )
        .unique(["session_id", "lap"])
    )
    total = leader.group_by("session_id").agg(total_laps=pl.col("lap").max())
    # Lap 1: green by definition; rain as of the start (lap 2's cutoff minus the
    # leader's first lap).
    first_time = (
        laps.filter(pl.col("lap") == 1).group_by("session_id").agg(first_lap_s=pl.col("y").min())
    )
    lap_two = leader.filter(pl.col("lap") == 2).join(first_time, on="session_id", how="inner")
    lap_one = lap_two.with_columns(
        lap=pl.lit(1, pl.Int64),
        cutoff_utc=pl.col("cutoff_utc")
        - pl.duration(milliseconds=(pl.col("first_lap_s") * 1000).cast(pl.Int64)),
        track_status=pl.lit("green"),
    ).drop("first_lap_s", "rain")
    start_rain = (
        lap_one.sort("cutoff_utc")
        .join_asof(
            weather.select("session_id", pl.col("time_utc").alias("cutoff_utc"), "rainfall").sort(
                "cutoff_utc"
            ),
            on="cutoff_utc",
            by="session_id",
            strategy="backward",
            check_sortedness=False,
        )
        .with_columns(rain=pl.col("rainfall").fill_null(False))
        .drop("rainfall")
    )
    rows = pl.concat([start_rain.select(leader.columns), leader]).sort("session_id", "lap")
    events = deployments(messages)
    neutral_events = (
        events.filter(pl.col("kind") != "RED")
        .sort("kind")
        .group_by("session_id", "lap")
        .agg(event=pl.col("kind").first())
    )
    reds = events.filter(pl.col("kind") == "RED").select("session_id", "lap", red=pl.lit(True))
    rows = (
        rows.join(total, on="session_id")
        .join(neutral_events, on=["session_id", "lap"], how="left")
        .join(reds.unique(), on=["session_id", "lap"], how="left")
        .with_columns(
            red=pl.col("red").fill_null(False),
            at_risk=pl.col("track_status") == "green",
            phase=pl.col("lap") / pl.col("total_laps"),
            neutral_now=pl.col("track_status") != "green",
        )
    )
    # Laps since the last lap that started neutralised (large when none yet).
    rows = rows.with_columns(
        last_neutral=pl.when(pl.col("neutral_now"))
        .then(pl.col("lap"))
        .otherwise(None)
        .forward_fill()
        .over("session_id", order_by="lap")
    ).with_columns(
        laps_since_neutral=(pl.col("lap") - pl.col("last_neutral")).fill_null(999).cast(pl.Int64)
    )
    return rows.select(
        "session_id",
        "circuit_id",
        "season",
        "lap",
        "total_laps",
        "phase",
        "rain",
        "laps_since_neutral",
        "at_risk",
        "event",
        "red",
    )


def _share(events: pl.DataFrame) -> float:
    """Share of events that are full safety cars."""
    return float(np.mean((events["event"] == "SC").to_numpy())) if events.height else 0.0


def design(rows: pl.DataFrame) -> np.ndarray:
    """Hazard design matrix in :data:`TERMS` order."""
    phase = rows["phase"].to_numpy().astype(float)
    lap_one = (rows["lap"] == 1).to_numpy().astype(float)
    restart = (
        ((rows["laps_since_neutral"] <= RESTART_LAPS) & (rows["lap"] > 1)).to_numpy().astype(float)
    )
    return np.column_stack(
        [
            np.ones(rows.height),
            lap_one,
            phase,
            phase**2,
            rows["rain"].to_numpy().astype(float),
            restart,
        ]
    )


def logistic_fit(
    x: np.ndarray, y: np.ndarray, offset: np.ndarray, l2: float, iterations: int = 50
) -> np.ndarray:
    """Newton-fitted logistic regression with an offset; L2 on all but the first term."""
    coef = np.zeros(x.shape[1])
    penalty = np.full(x.shape[1], l2)
    penalty[0] = 0.0
    for _ in range(iterations):
        p = 1.0 / (1.0 + np.exp(-(x @ coef + offset)))
        gradient = x.T @ (y - p) - penalty * coef
        hessian = (x * (p * (1 - p))[:, None]).T @ x + np.diag(penalty)
        step = np.linalg.solve(hessian, gradient)
        coef += step
        if np.max(np.abs(step)) < 1e-8:
            break
    return coef


@dataclass
class SafetyCarModel:
    """Per-lap probability that an SC or VSC is deployed.

    Attributes:
        kind: ``constant`` or ``logistic``.
        circuit_prior: Pseudo-events for the circuit offset (larger shrinks more).
        l2: Ridge penalty on the logistic terms.
    """

    kind: str = "logistic"
    circuit_prior: float = 2.0
    l2: float = 1.0
    coef: list[float] = field(default_factory=list)
    circuits: dict[str, float] = field(default_factory=dict)
    sc_share: dict[str, float] = field(default_factory=dict)
    trained_on: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in ("constant", "logistic"):
            raise ValueError(f"unknown safety-car model {self.kind!r}")

    def fit(self, rows: pl.DataFrame) -> None:
        """Fit on at-risk laps."""
        risk = rows.filter(pl.col("at_risk"))
        y = risk["event"].is_not_null().to_numpy().astype(float)
        if y.sum() == 0:
            raise ValueError("no deployments to fit on")
        events = risk.filter(pl.col("event").is_not_null())
        first = events.filter(pl.col("lap") == 1)
        later = events.filter(pl.col("lap") > 1)
        overall = _share(events)
        self.sc_share = {
            "lap_1": _share(first) if first.height else overall,
            "later": _share(later) if later.height else overall,
        }
        self.trained_on = {
            "races": risk["session_id"].n_unique(),
            "laps": risk.height,
            "events": int(y.sum()),
        }
        if self.kind == "constant":
            rate = float(y.mean())
            self.coef = [float(np.log(rate / (1 - rate)))]
            self.circuits = {}
            return
        x = design(risk)
        coef = logistic_fit(x, y, np.zeros(len(y)), self.l2)
        p = 1.0 / (1.0 + np.exp(-(x @ coef)))
        frame = risk.select("circuit_id").with_columns(p=pl.Series(p), y=pl.Series(y))
        per = frame.group_by("circuit_id").agg(
            observed=pl.col("y").sum(), expected=pl.col("p").sum()
        )
        self.circuits = {
            str(r["circuit_id"]): float(
                np.log((r["observed"] + self.circuit_prior) / (r["expected"] + self.circuit_prior))
            )
            for r in per.iter_rows(named=True)
        }
        offset = self._offset(risk)
        self.coef = [float(c) for c in logistic_fit(x, y, offset, self.l2)]

    def _offset(self, rows: pl.DataFrame) -> np.ndarray:
        return np.array([self.circuits.get(c, 0.0) for c in rows["circuit_id"].to_list()])

    def predict(self, rows: pl.DataFrame) -> np.ndarray:
        """Per-lap deployment probability (meaningful for at-risk laps)."""
        if self.kind == "constant":
            return np.full(rows.height, 1.0 / (1.0 + np.exp(-self.coef[0])))
        eta = design(rows) @ np.array(self.coef) + self._offset(rows)
        return np.asarray(1.0 / (1.0 + np.exp(-eta)), dtype=np.float64)

    def deployment(self, query: HazardQuery) -> DeploymentProbability:
        """Probability of a deployment on the queried lap, split into SC and VSC."""
        row = pl.DataFrame(
            {
                "circuit_id": [query.circuit_id],
                "lap": [query.lap],
                "phase": [query.lap / query.total_laps],
                "rain": [query.rain],
                "laps_since_neutral": [query.laps_since_neutral],
            }
        )
        p = float(self.predict(row)[0])
        share = self.sc_share["lap_1"] if query.lap == 1 else self.sc_share["later"]
        return DeploymentProbability(
            any=p, safety_car=p * share, virtual_safety_car=p * (1 - share)
        )

    def remaining(
        self, circuit_id: str, from_lap: int, total_laps: int, rain: bool = False
    ) -> dict[str, float]:
        """Probability of at least one deployment from ``from_lap`` to the end.

        Assumes every remaining lap starts under green and no restart is pending,
        so it is an upper-bound-style summary for the simulator's checks; the
        simulator itself draws lap by lap.
        """
        lap_numbers = list(range(from_lap, total_laps + 1))
        if not lap_numbers:
            return {"any": 0.0, "sc": 0.0, "vsc": 0.0}
        rows = pl.DataFrame(
            {
                "circuit_id": [circuit_id] * len(lap_numbers),
                "lap": lap_numbers,
                "phase": [lap / total_laps for lap in lap_numbers],
                "rain": [rain] * len(lap_numbers),
                "laps_since_neutral": [999] * len(lap_numbers),
            }
        )
        p = self.predict(rows)
        share = np.where(
            np.array(lap_numbers) == 1, self.sc_share["lap_1"], self.sc_share["later"]
        )
        return {
            "any": float(1 - np.prod(1 - p)),
            "sc": float(1 - np.prod(1 - p * share)),
            "vsc": float(1 - np.prod(1 - p * (1 - share))),
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "circuit_prior": self.circuit_prior,
            "l2": self.l2,
            "terms": list(TERMS) if self.kind == "logistic" else ["constant"],
            "coef": self.coef,
            "circuits": self.circuits,
            "sc_share": self.sc_share,
            "trained_on": self.trained_on,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SafetyCarModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            circuit_prior=float(data["circuit_prior"]),
            l2=float(data["l2"]),
            coef=[float(c) for c in data["coef"]],
            circuits={str(k): float(v) for k, v in data["circuits"].items()},
            sc_share={str(k): float(v) for k, v in data["sc_share"].items()},
            trained_on={str(k): int(v) for k, v in data["trained_on"].items()},
        )


def probability_metrics(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    """Log loss, Brier score, event rate and mean prediction."""
    p = np.clip(p, EPS, 1 - EPS)
    return {
        "n": len(y),
        "events": int(y.sum()),
        "log_loss": round(float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))), 5),
        "brier": round(float(np.mean((p - y) ** 2)), 5),
        "event_rate": round(float(np.mean(y)), 5),
        "mean_prediction": round(float(np.mean(p)), 5),
    }


def reliability_bins(y: np.ndarray, p: np.ndarray, bins: int) -> list[dict[str, float]]:
    """Mean prediction and observed rate per quantile bin of the predictions."""
    order = np.argsort(p)
    rows = []
    for chunk in np.array_split(order, bins):
        if chunk.size == 0:
            continue
        rows.append(
            {
                "n": int(chunk.size),
                "events": int(y[chunk].sum()),
                "mean_prediction": round(float(p[chunk].mean()), 5),
                "observed": round(float(y[chunk].mean()), 5),
            }
        )
    return rows


def checkpoint_outcomes(rows: pl.DataFrame, p: np.ndarray) -> pl.DataFrame:
    """Per race and checkpoint: predicted and observed 'at least one more deployment'.

    The prediction multiplies the per-lap probabilities of the remaining laps as if
    each started under green (the same summary as :meth:`SafetyCarModel.remaining`).
    """
    scored = rows.with_columns(p=pl.Series(p), y=pl.col("event").is_not_null() & pl.col("at_risk"))
    out = []
    for fraction in CHECKPOINTS:
        start = (pl.col("total_laps") * fraction).floor().cast(pl.Int64).clip(lower_bound=1)
        rest = scored.filter(pl.col("lap") >= start)
        out.append(
            rest.group_by("session_id")
            .agg(
                predicted=1 - (1 - pl.col("p")).product(),
                observed=pl.col("y").any(),
            )
            .with_columns(checkpoint=pl.lit(fraction))
        )
    return pl.concat(out)


def evaluate_safety_car(
    rows: pl.DataFrame, specs: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """Leave-one-season-out evaluation of each specification."""
    seasons = sorted(set(rows["season"].to_list()))
    report: dict[str, Any] = {
        "data": {
            "races": rows["session_id"].n_unique(),
            "laps": rows.height,
            "at_risk_laps": int(rows["at_risk"].sum()),
            "deployments": {
                kind: int(((rows["event"] == kind) & rows["at_risk"]).sum())
                for kind in ("SC", "VSC")
            },
            "deployments_while_neutralised": int(
                (rows["event"].is_not_null() & ~rows["at_risk"]).sum()
            ),
            "red_flags": int(rows["red"].sum()),
        },
        "models": {},
    }
    for name, spec in specs.items():
        parts = []
        for season in seasons:
            model = SafetyCarModel(**spec)
            model.fit(rows.filter(pl.col("season") != season))
            held = rows.filter(pl.col("season") == season)
            parts.append(held.with_columns(p=pl.Series(model.predict(held))))
        scored = pl.concat(parts)
        risk = scored.filter(pl.col("at_risk"))
        y = risk["event"].is_not_null().to_numpy().astype(float)
        p = risk["p"].to_numpy()
        lap_groups = {
            "all": pl.lit(True),
            "lap_1": pl.col("lap") == 1,
            "later": pl.col("lap") > 1,
            "rain": pl.col("rain"),
            "dry": ~pl.col("rain"),
        }
        per_lap = {}
        for group, condition in lap_groups.items():
            subset = risk.filter(condition)
            if subset.height:
                per_lap[group] = probability_metrics(
                    subset["event"].is_not_null().to_numpy().astype(float), subset["p"].to_numpy()
                )
        checkpoints = checkpoint_outcomes(scored, scored["p"].to_numpy())
        report["models"][name] = {
            "spec": dict(spec),
            "per_lap": per_lap,
            "reliability": reliability_bins(y, p, CALIBRATION_BINS),
            "rest_of_race": {
                str(fraction): probability_metrics(
                    part["observed"].to_numpy().astype(float), part["predicted"].to_numpy()
                )
                for (fraction,), part in checkpoints.group_by("checkpoint", maintain_order=True)
            },
        }
    return report


__all__ = [
    "CHECKPOINTS",
    "TERMS",
    "SafetyCarModel",
    "checkpoint_outcomes",
    "deployments",
    "design",
    "evaluate_safety_car",
    "hazard_laps",
    "logistic_fit",
    "probability_metrics",
    "reliability_bins",
]
