"""Practice intelligence (M03): race-day priors from practice, qualifying and form.

Two priors per weekend, both built only from sessions that end before the race
(decision M2):

* **Relative race pace** of each driver (percent of the race's median lap, minus
  the field median): ``form`` (baseline B0: exponentially weighted mean of the
  driver's earlier races), ``quali`` (B1: form plus the qualifying gap) or ``full``
  (also practice long-run and short-run pace, the driver's and the team's), each a
  Huber-weighted linear model; intervals are split-conformal residual quantiles
  from inner event-grouped folds, separately for drivers with and without a
  practice long run.
* **Wear per compound** at the event (s/lap of tyre age): ``circuit`` (baseline:
  earlier races at the circuit, shrunk to the compound mean) or ``blend`` (the
  baseline moved toward the practice long-run estimate by a fitted fraction).
  Compound offsets come from circuit history only: practice cannot separate fuel
  loads between runs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.calibration import conformal_quantile
from apex.models.pace import huber_lstsq
from apex.models.practice_data import DRY, PLAUSIBLE_RATIO, RUN_BAND
from apex.models.protocols import (
    CompoundPrior,
    DriverPaceInputs,
    DriverPacePrior,
    Interval,
    WeekendPriors,
)
from apex.models.validation import grouped_folds

FORM_HALF_LIFE = 4.0
PACE_KINDS = ("form", "quali", "full")
WEAR_KINDS = ("circuit", "blend")
LEVELS = (0.8, 0.95)
CIRCUIT_PRIOR = 2.0
MIN_PRACTICE_WEAR_LAPS = 10
LONGRUN_SESSIONS = ("FP2",)
LONGRUN_PRIOR_LAPS = 10.0
PACE_CLIP_PCT = 3.0
PRACTICE_DEV_CLIP = 0.15
DEFAULT_WEAR = 0.05
MIN_WEAR_LAPS = 100
PACE_TERMS = {
    "form": (),
    "quali": ("form", "form_missing", "quali", "quali_missing", "constant"),
    "full": ("form", "form_missing", "quali", "quali_missing", "longrun", "constant"),
}


def form_for(
    history: Mapping[str, Sequence[float]], entries: Sequence[tuple[str, str | None]]
) -> dict[str, tuple[float | None, int]]:
    """Form of each ``(driver, team)`` entry from earlier race paces (percent).

    Exponentially weighted mean (half-life :data:`FORM_HALF_LIFE` races, latest
    last in ``history``); a driver without races takes the mean form of team-mates
    who have one; otherwise None.
    """
    own: dict[str, float] = {}
    for driver, _ in entries:
        past = history.get(driver, [])
        if past:
            weights = 0.5 ** (np.arange(len(past))[::-1] / FORM_HALF_LIFE)
            own[driver] = float(np.average(np.asarray(past, dtype=float), weights=weights))
    out: dict[str, tuple[float | None, int]] = {}
    for driver, team in entries:
        if driver in own:
            out[driver] = (own[driver], len(history[driver]))
            continue
        mates = [own[d] for d, t in entries if t == team and d != driver and d in own]
        out[driver] = (float(np.mean(mates)), 0) if mates else (None, 0)
    return out


def race_history(targets: pl.DataFrame) -> dict[str, list[float]]:
    """Each driver's race paces (percent) in race order, from :func:`race_targets` rows."""
    history: dict[str, list[float]] = {}
    for driver, value in targets.sort("race_start").select("driver_id", "rel_pace").iter_rows():
        history.setdefault(str(driver), []).append(100.0 * float(value))
    return history


def season_form(targets: pl.DataFrame) -> pl.DataFrame:
    """As-of form of every driver at every race (:func:`form_for` on earlier races).

    Args:
        targets: ``event_id, race_start, driver_id, team_id, rel_pace``.

    Returns:
        ``event_id, driver_id, form`` (percent, like the target), ``form_races``.
    """
    races = targets.select("event_id", "race_start").unique().sort("race_start")
    history: dict[str, list[float]] = {}
    rows = []
    for event_id, _ in races.iter_rows():
        current = targets.filter(pl.col("event_id") == event_id)
        entries = [(str(d), t) for d, t in current.select("driver_id", "team_id").iter_rows()]
        for driver, (form, count) in form_for(history, entries).items():
            rows.append(
                {"event_id": event_id, "driver_id": driver, "form": form, "form_races": count}
            )
        for driver, value in current.select("driver_id", "rel_pace").iter_rows():
            history.setdefault(str(driver), []).append(100.0 * float(value))
    return pl.DataFrame(
        rows,
        schema={
            "event_id": pl.String,
            "driver_id": pl.String,
            "form": pl.Float64,
            "form_races": pl.Int64,
        },
    )


@dataclass(frozen=True, slots=True)
class TyreReference:
    """Compound offsets, wear and fuel trend used to correct practice long runs."""

    offset: dict[str, float]
    wear: dict[str, float]
    fuel: float

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {"offset": self.offset, "wear": self.wear, "fuel": self.fuel}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TyreReference:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            offset={k: float(v) for k, v in data["offset"].items()},
            wear={k: float(v) for k, v in data["wear"].items()},
            fuel=float(data["fuel"]),
        )

    @classmethod
    def from_tyres(cls, tyres: pl.DataFrame) -> TyreReference:
        """Medians over the given races' fits."""
        offset = {
            c: float(np.median(part["offset"].to_numpy()))
            for (c,), part in tyres.group_by("compound")
        }
        wear = {
            c: float(np.median(part["wear"].to_numpy()))
            for (c,), part in tyres.group_by("compound")
        }
        return cls(
            offset={c: offset.get(c, 0.0) for c in DRY},
            wear={c: wear.get(c, 0.05) for c in DRY},
            fuel=float(np.median(tyres["fuel"].to_numpy())),
        )


def practice_pace(
    runs: pl.DataFrame,
    short: pl.DataFrame,
    ref: TyreReference,
    sessions: Sequence[str] = LONGRUN_SESSIONS,
) -> pl.DataFrame:
    """Per event and driver: long-run and short-run pace relative to the field.

    A run's corrected time is its median minus the compound offset and the wear
    at its mean tyre age; it is compared with the session's median run (percent),
    clipped to ±:data:`PACE_CLIP_PCT`. The driver's long-run pace is the
    lap-weighted mean over the runs of ``sessions``, shrunk toward the field by
    ``laps / (laps + LONGRUN_PRIOR_LAPS)``; the team's is the same over both cars.
    Only FP2 by default: it is where teams run race simulations (FP1 runs are
    mostly set-up work and FP3 runs are short), and only FP2 long runs explained
    race pace beyond qualifying and form (decision M3).

    Returns:
        ``event_id, driver_id, longrun, longrun_laps, longrun_team, shortrun``.
    """
    runs = runs.filter(pl.col("session_type").is_in(list(sessions)))
    corrected = runs.with_columns(
        corrected=pl.col("median_s")
        - pl.col("compound").replace_strict(ref.offset, default=0.0)
        - pl.col("compound").replace_strict(ref.wear, default=0.05) * pl.col("mean_age")
    ).with_columns(
        rel=(
            100.0 * (pl.col("corrected") / pl.col("corrected").median().over("session_id") - 1.0)
        ).clip(-PACE_CLIP_PCT, PACE_CLIP_PCT)
    )
    shrink = pl.col("run_laps").sum() / (pl.col("run_laps").sum() + LONGRUN_PRIOR_LAPS)
    driver = corrected.group_by("event_id", "driver_id").agg(
        longrun=shrink * (pl.col("rel") * pl.col("run_laps")).sum() / pl.col("run_laps").sum(),
        longrun_laps=pl.col("run_laps").sum(),
        team_id=pl.col("team_id").first(),
    )
    team = corrected.group_by("event_id", "team_id").agg(
        longrun_team=shrink * (pl.col("rel") * pl.col("run_laps")).sum() / pl.col("run_laps").sum()
    )
    shortrun = short.group_by("event_id", "driver_id").agg(
        shortrun=(100.0 * pl.col("rel_best").min()).clip(-PACE_CLIP_PCT, PACE_CLIP_PCT)
    )
    return (
        driver.join(team, on=["event_id", "team_id"], how="left")
        .drop("team_id")
        .join(shortrun, on=["event_id", "driver_id"], how="full", coalesce=True)
    )


def weekend_table(
    targets: pl.DataFrame,
    form: pl.DataFrame,
    quali: pl.DataFrame,
    pace: pl.DataFrame,
) -> pl.DataFrame:
    """One row per race and driver with the target (percent) and every input."""
    team_pace = pace.select("event_id", "driver_id", "longrun_team")
    table = (
        targets.with_columns(target=100.0 * pl.col("rel_pace"))
        .join(form, on=["event_id", "driver_id"], how="left")
        .join(
            quali.with_columns(quali=100.0 * pl.col("rel_quali")).drop("rel_quali"),
            on=["event_id", "driver_id"],
            how="left",
        )
        .join(pace.drop("longrun_team"), on=["event_id", "driver_id"], how="left")
        .join(team_pace, on=["event_id", "driver_id"], how="left")
    )
    # A driver without a long run still has the team's when the teammate ran one.
    team_fill = table.group_by("event_id", "team_id").agg(team_fill=pl.col("longrun_team").max())
    return (
        table.join(team_fill, on=["event_id", "team_id"], how="left")
        .with_columns(
            longrun_team=pl.coalesce("longrun_team", "team_fill"),
            longrun_laps=pl.col("longrun_laps").fill_null(0),
        )
        .drop("team_fill")
        .sort("race_start", "driver_id")
    )


def pace_design(rows: pl.DataFrame, terms: Sequence[str]) -> np.ndarray:
    """Design matrix: missing inputs are 0 with a ``*_missing`` indicator."""
    columns = []
    for term in terms:
        if term == "constant":
            columns.append(np.ones(rows.height))
        elif term.endswith("_missing"):
            base = term.removesuffix("_missing")
            columns.append(rows[base].is_null().to_numpy().astype(float))
        else:
            columns.append(rows[term].fill_null(0.0).to_numpy().astype(float))
    return np.column_stack(columns) if columns else np.zeros((rows.height, 0))


@dataclass
class PacePrior:
    """Relative race pace prior (percent of the race's median lap).

    Attributes:
        kind: One of :data:`PACE_KINDS`.
        inner_folds: Event-grouped folds for the interval calibration.
    """

    kind: str = "full"
    inner_folds: int = 4
    coef: list[float] = field(default_factory=list)
    bounds: dict[str, dict[str, tuple[float, float]]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in PACE_KINDS:
            raise ValueError(f"unknown pace prior {self.kind!r}")

    @property
    def terms(self) -> tuple[str, ...]:
        """Design terms (none for ``form``, which predicts the form itself)."""
        return PACE_TERMS[self.kind]

    def _point_fit(self, rows: pl.DataFrame) -> None:
        if self.kind == "form":
            self.coef = []
            return
        x = pace_design(rows, self.terms)
        self.coef = [float(c) for c in huber_lstsq(x, rows["target"].to_numpy())]

    def predict(self, rows: pl.DataFrame) -> np.ndarray:
        """Point prediction (percent)."""
        if self.kind == "form":
            return np.asarray(rows["form"].fill_null(0.0).to_numpy(), dtype=np.float64)
        return np.asarray(pace_design(rows, self.terms) @ np.array(self.coef), dtype=np.float64)

    def fit(self, rows: pl.DataFrame) -> None:
        """Fit the terms, then interval bounds from inner event-grouped residuals."""
        events = rows["event_id"].unique().to_list()
        parts = []
        if len(events) >= self.inner_folds:
            for held in grouped_folds(events, self.inner_folds):
                inner = PacePrior(self.kind, self.inner_folds)
                inner._point_fit(rows.filter(~pl.col("event_id").is_in(held)))
                test = rows.filter(pl.col("event_id").is_in(held))
                parts.append(test.with_columns(residual=pl.col("target") - inner.predict(test)))
        self._point_fit(rows)
        pool = (
            pl.concat(parts)
            if parts
            else rows.with_columns(residual=pl.col("target") - self.predict(rows))
        )
        self.bounds = {}
        for group, condition in _interval_groups().items():
            values = pool.filter(condition)["residual"].to_numpy()
            if values.size < 20:
                values = pool["residual"].to_numpy()
            self.bounds[group] = {
                str(lv): (
                    conformal_quantile(values, (1 - lv) / 2),
                    conformal_quantile(values, 1 - (1 - lv) / 2),
                )
                for lv in LEVELS
            }

    def score(self, rows: pl.DataFrame) -> pl.DataFrame:
        """Rows with ``pred``, ``error`` and interval columns (percent)."""
        if not self.bounds:
            raise ValueError("the pace prior has no interval bounds: fit it first")
        out = rows.with_columns(pred=pl.Series(self.predict(rows), dtype=pl.Float64))
        group = pl.when(pl.col("longrun").is_not_null()).then(pl.lit("longrun"))
        out = out.with_columns(
            error=pl.col("target") - pl.col("pred"),
            interval_group=group.otherwise(pl.lit("no_longrun")),
        )
        for lv in LEVELS:
            key = str(lv)
            low = {g: b[key][0] for g, b in self.bounds.items()}
            high = {g: b[key][1] for g, b in self.bounds.items()}
            out = out.with_columns(
                (pl.col("pred") + pl.col("interval_group").replace_strict(low)).alias(
                    f"low_{key}"
                ),
                (pl.col("pred") + pl.col("interval_group").replace_strict(high)).alias(
                    f"high_{key}"
                ),
            )
        return out

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "inner_folds": self.inner_folds,
            "terms": list(self.terms),
            "coef": self.coef,
            "bounds": {g: {k: list(v) for k, v in b.items()} for g, b in self.bounds.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PacePrior:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            inner_folds=int(data["inner_folds"]),
            coef=[float(c) for c in data["coef"]],
            bounds={
                g: {k: (float(v[0]), float(v[1])) for k, v in b.items()}
                for g, b in data["bounds"].items()
            },
        )


def _interval_groups() -> dict[str, pl.Expr]:
    return {"longrun": pl.col("longrun").is_not_null(), "no_longrun": pl.col("longrun").is_null()}


def pace_metrics(scored: pl.DataFrame) -> list[dict[str, Any]]:
    """MAE (s and percent), bias, rank correlation per race, coverage; per group."""
    groups = {
        "all": pl.lit(True),
        "with_longrun": pl.col("longrun").is_not_null(),
        "no_longrun": pl.col("longrun").is_null(),
        "no_form": pl.col("form").is_null(),
    }
    rows = []
    for name, condition in groups.items():
        part = scored.filter(condition)
        if part.height == 0:
            continue
        seconds = (part["error"] * part["median_lap"] / 100.0).to_numpy()
        row: dict[str, Any] = {
            "group": name,
            "n": part.height,
            "mae_s": round(float(np.mean(np.abs(seconds))), 4),
            "mae_pct": round(float(np.mean(np.abs(part["error"].to_numpy()))), 4),
            "bias_s": round(float(np.mean(seconds)), 4),
        }
        for lv in LEVELS:
            inside = (part["target"] >= part[f"low_{lv}"]) & (part["target"] <= part[f"high_{lv}"])
            row[f"coverage_{lv}"] = round(float(np.mean(inside.to_numpy())), 4)
        if name == "all":
            row["spearman_per_race"] = round(_mean_spearman(part), 4)
        rows.append(row)
    return rows


def _mean_spearman(scored: pl.DataFrame) -> float:
    values = []
    for _, race in scored.group_by("event_id"):
        if race.height >= 5:
            rho = race.select(pl.corr("target", "pred", method="spearman")).item()
            if rho is not None and np.isfinite(rho):
                values.append(float(rho))
    return float(np.mean(values)) if values else float("nan")


# ---------------------------------------------------------------- wear


def practice_wear(runs: pl.DataFrame, fuel: float) -> pl.DataFrame:
    """Per event and compound: lap-weighted mean of run slope minus the fuel trend."""
    return (
        runs.with_columns(wear=pl.col("slope") - fuel)
        .group_by("event_id", "compound")
        .agg(
            practice_wear=(pl.col("wear") * pl.col("run_laps")).sum() / pl.col("run_laps").sum(),
            practice_laps=pl.col("run_laps").sum(),
        )
    )


@dataclass
class WearPrior:
    """Wear prior per circuit and compound (s/lap), optionally moved by practice.

    Practice slopes are biased (lighter, varied fuel loads) and about five times
    as spread as race wear, so practice enters as a deviation: the event's
    practice wear minus the compound's typical practice wear, clipped to
    ±:data:`PRACTICE_DEV_CLIP`, times a fitted weight (decision M4).

    Attributes:
        kind: ``circuit`` or ``blend``.
        circuit_prior: Pseudo-races of the compound mean in each circuit's estimate.
    """

    kind: str = "blend"
    circuit_prior: float = CIRCUIT_PRIOR
    compound: dict[str, float] = field(default_factory=dict)
    circuits: dict[str, dict[str, float]] = field(default_factory=dict)
    offsets: dict[str, dict[str, float]] = field(default_factory=dict)
    compound_offset: dict[str, float] = field(default_factory=dict)
    practice_center: dict[str, float] = field(default_factory=dict)
    fuel: float = 0.0
    weight: float = 0.0
    bounds: dict[str, tuple[float, float]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in WEAR_KINDS:
            raise ValueError(f"unknown wear prior {self.kind!r}")

    def _history(self, tyres: pl.DataFrame) -> None:
        # A compound run for only a few laps in a race gives an unreliable wear fit.
        tyres = tyres.filter(pl.col("laps") >= MIN_WEAR_LAPS)
        self.compound = {
            str(c): float(np.median(p["wear"].to_numpy()))
            for (c,), p in tyres.group_by("compound")
        }
        self.compound_offset = {
            str(c): float(np.median(p["offset"].to_numpy()))
            for (c,), p in tyres.group_by("compound")
        }
        self.fuel = float(np.median(tyres["fuel"].to_numpy()))
        self.circuits, self.offsets = {}, {}
        k = self.circuit_prior
        for (circuit, compound), part in tyres.group_by("circuit_id", "compound"):
            n = part.height
            mean_wear = self.compound[str(compound)]
            mean_offset = self.compound_offset[str(compound)]
            self.circuits.setdefault(str(circuit), {})[str(compound)] = (
                float(part["wear"].sum()) + k * mean_wear
            ) / (n + k)
            self.offsets.setdefault(str(circuit), {})[str(compound)] = (
                float(part["offset"].sum()) + k * mean_offset
            ) / (n + k)

    def baseline(self, rows: pl.DataFrame) -> np.ndarray:
        """Circuit-history wear for each row (``circuit_id``, ``compound``)."""
        return np.array(
            [
                self.circuits.get(c, {}).get(k, self.compound.get(k, DEFAULT_WEAR))
                for c, k in rows.select("circuit_id", "compound").iter_rows()
            ],
            dtype=np.float64,
        )

    def deviation(self, rows: pl.DataFrame) -> np.ndarray:
        """Clipped practice deviation per row; 0 when practice is missing or thin."""
        if "practice_wear" not in rows.columns:
            return np.zeros(rows.height)
        practice = rows["practice_wear"].fill_null(np.nan).to_numpy().astype(float)
        center = np.array(
            [self.practice_center.get(c, np.nan) for c in rows["compound"].to_list()], dtype=float
        )
        enough = (rows["practice_laps"].fill_null(0) >= MIN_PRACTICE_WEAR_LAPS).to_numpy()
        dev = np.clip(practice - center, -PRACTICE_DEV_CLIP, PRACTICE_DEV_CLIP)
        return np.where(enough & np.isfinite(dev), dev, 0.0)

    def predict(self, rows: pl.DataFrame) -> np.ndarray:
        """Wear prior for each row (``circuit_id``, ``compound``, practice columns)."""
        base = self.baseline(rows)
        if self.kind == "circuit":
            return base
        return np.asarray(base + self.weight * self.deviation(rows), dtype=np.float64)

    def fit(self, tyres: pl.DataFrame, rows: pl.DataFrame) -> None:
        """Circuit history from ``tyres``; the practice weight and bounds from ``rows``.

        ``rows`` are races with ``wear`` (target) and the practice columns. Each
        race's baseline for the weight and the bounds is computed without that race
        (leave-one-race-out), so neither is fitted against a baseline that already
        contains the race.
        """
        self._history(tyres)
        usable = rows.filter(pl.col("practice_laps").fill_null(0) >= MIN_PRACTICE_WEAR_LAPS)
        self.practice_center = {
            str(c): float(np.median(p["practice_wear"].drop_nulls().to_numpy()))
            for (c,), p in usable.group_by("compound")
            if p["practice_wear"].drop_nulls().len() > 0
        }
        held_out = np.empty(rows.height)
        for i, (event_id, circuit, compound) in enumerate(
            rows.select("event_id", "circuit_id", "compound").iter_rows()
        ):
            others = tyres.filter(
                (pl.col("event_id") != event_id) & (pl.col("laps") >= MIN_WEAR_LAPS)
            )
            same = others.filter(
                (pl.col("circuit_id") == circuit) & (pl.col("compound") == compound)
            )
            pool = others.filter(pl.col("compound") == compound)["wear"].to_numpy()
            mean = float(np.median(pool)) if pool.size else DEFAULT_WEAR
            held_out[i] = (float(same["wear"].sum()) + self.circuit_prior * mean) / (
                same.height + self.circuit_prior
            )
        target = rows["wear"].to_numpy().astype(float)
        dev = self.deviation(rows)
        self.weight = 0.0
        if self.kind == "blend" and float(np.dot(dev, dev)) > 0:
            weight = float(np.dot(dev, target - held_out) / np.dot(dev, dev))
            self.weight = float(np.clip(weight, 0.0, 1.0))
        residual = target - (held_out + self.weight * dev)
        self.bounds = {
            str(lv): (
                conformal_quantile(residual, (1 - lv) / 2),
                conformal_quantile(residual, 1 - (1 - lv) / 2),
            )
            for lv in LEVELS
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "kind": self.kind,
            "circuit_prior": self.circuit_prior,
            "compound": self.compound,
            "circuits": self.circuits,
            "offsets": self.offsets,
            "compound_offset": self.compound_offset,
            "practice_center": self.practice_center,
            "fuel": self.fuel,
            "weight": self.weight,
            "bounds": {k: list(v) for k, v in self.bounds.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WearPrior:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            kind=str(data["kind"]),
            circuit_prior=float(data["circuit_prior"]),
            compound={k: float(v) for k, v in data["compound"].items()},
            circuits={c: {k: float(v) for k, v in d.items()} for c, d in data["circuits"].items()},
            offsets={c: {k: float(v) for k, v in d.items()} for c, d in data["offsets"].items()},
            compound_offset={k: float(v) for k, v in data["compound_offset"].items()},
            practice_center={k: float(v) for k, v in data["practice_center"].items()},
            fuel=float(data["fuel"]),
            weight=float(data["weight"]),
            bounds={k: (float(v[0]), float(v[1])) for k, v in data["bounds"].items()},
        )


def wear_table(
    tyres: pl.DataFrame, runs: pl.DataFrame, fuel: float, min_laps: int = MIN_WEAR_LAPS
) -> pl.DataFrame:
    """Race wear targets (compounds with at least ``min_laps`` laps) with practice wear."""
    return (
        tyres.filter(pl.col("laps") >= min_laps)
        .join(practice_wear(runs, fuel), on=["event_id", "compound"], how="left")
        .sort("event_id", "compound")
    )


@dataclass
class PracticeModel:
    """The registered practice model: pace prior, wear prior and run correction.

    ``run_band`` and ``run_plausible`` are the long-run rule it was trained with
    (:func:`apex.models.practice_data.long_runs`), applied again at prediction time.
    """

    pace: PacePrior
    wear: WearPrior
    reference: TyreReference
    run_band: float = RUN_BAND
    run_plausible: float = PLAUSIBLE_RATIO

    def weekend_priors(
        self,
        event_id: str,
        circuit_id: str,
        drivers: Sequence[DriverPaceInputs],
        practice_wear: Mapping[str, tuple[float, int]],
    ) -> WeekendPriors:
        """Priors for one weekend (see :class:`apex.models.protocols.PracticePriorPredictor`)."""
        rows = pl.DataFrame(
            [
                {
                    "event_id": event_id,
                    "driver_id": d.driver_id,
                    "form": d.form,
                    "quali": d.quali,
                    "longrun": d.longrun,
                    "longrun_laps": d.longrun_laps,
                    "target": 0.0,
                }
                for d in drivers
            ],
            schema={
                "event_id": pl.String,
                "driver_id": pl.String,
                "form": pl.Float64,
                "quali": pl.Float64,
                "longrun": pl.Float64,
                "longrun_laps": pl.Int64,
                "target": pl.Float64,
            },
        )
        scored = self.pace.score(rows) if rows.height else rows
        pace = tuple(
            DriverPacePrior(
                driver_id=d.driver_id,
                pace_pct=_interval(row, "pred", "low_{}", "high_{}"),
                inputs=d,
            )
            for d, row in zip(drivers, scored.iter_rows(named=True), strict=True)
        )
        tyre_rows = pl.DataFrame(
            [
                {
                    "circuit_id": circuit_id,
                    "compound": c,
                    "practice_wear": practice_wear.get(c, (None, 0))[0],
                    "practice_laps": practice_wear.get(c, (None, 0))[1],
                }
                for c in DRY
            ],
            schema={
                "circuit_id": pl.String,
                "compound": pl.String,
                "practice_wear": pl.Float64,
                "practice_laps": pl.Int64,
            },
        )
        wear = self.wear.predict(tyre_rows)
        compounds = tuple(
            CompoundPrior(
                compound=c,
                wear=Interval(
                    estimate=float(w),
                    low_80=float(w + self.wear.bounds["0.8"][0]),
                    high_80=float(w + self.wear.bounds["0.8"][1]),
                    low_95=float(w + self.wear.bounds["0.95"][0]),
                    high_95=float(w + self.wear.bounds["0.95"][1]),
                ),
                offset_s=self.wear.offsets.get(circuit_id, {}).get(
                    c, self.wear.compound_offset.get(c, 0.0)
                ),
                practice_wear=practice_wear.get(c, (None, 0))[0],
                practice_laps=int(practice_wear.get(c, (None, 0))[1]),
            )
            for c, w in zip(DRY, wear, strict=True)
        )
        return WeekendPriors(event_id, circuit_id, pace, compounds)

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "pace": self.pace.to_dict(),
            "wear": self.wear.to_dict(),
            "reference": self.reference.to_dict(),
            "run_band": self.run_band,
            "run_plausible": self.run_plausible,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PracticeModel:
        """Rebuild from :meth:`to_dict`."""
        return cls(
            pace=PacePrior.from_dict(data["pace"]),
            wear=WearPrior.from_dict(data["wear"]),
            reference=TyreReference.from_dict(data["reference"]),
            run_band=float(data["run_band"]),
            run_plausible=float(data["run_plausible"]),
        )


def _interval(row: Mapping[str, Any], point: str, low: str, high: str) -> Interval:
    return Interval(
        estimate=float(row[point]),
        low_80=float(row[low.format(0.8)]),
        high_80=float(row[high.format(0.8)]),
        low_95=float(row[low.format(0.95)]),
        high_95=float(row[high.format(0.95)]),
    )


def stint_forecast_mae(
    race_laps: pl.DataFrame, wear: Mapping[tuple[str, str], float], fuel: float
) -> dict[str, float]:
    """MAE of race stint forecasts using a wear value per (event, compound).

    After a stint's first 3 clean laps, later laps are forecast as the anchor plus
    ``fuel * Δlap + wear * Δage``; the anchor is the mean of the first three laps'
    times with the same terms removed.
    """
    errors = []
    for (event_id, _driver, _stint), part in race_laps.group_by(
        "event_id", "driver_id", "stint_number"
    ):
        part = part.sort("lap")
        if part.height < 6:
            continue
        compound = str(part["compound"][0])
        w = wear.get((str(event_id), compound))
        if w is None:
            continue
        laps = part["lap"].to_numpy().astype(float)
        ages = part["tyre_age"].to_numpy().astype(float)
        times = part["y"].to_numpy()
        model = fuel * laps + w * ages
        anchor = float(np.mean(times[:3] - model[:3]))
        errors.append(np.abs(times[3:] - (anchor + model[3:])))
    flat = np.concatenate(errors) if errors else np.array([np.nan])
    return {"laps": int(flat.size), "mae_s": round(float(np.nanmean(flat)), 4)}


__all__ = [
    "PACE_KINDS",
    "WEAR_KINDS",
    "PacePrior",
    "PracticeModel",
    "TyreReference",
    "WearPrior",
    "form_for",
    "pace_design",
    "pace_metrics",
    "practice_pace",
    "practice_wear",
    "race_history",
    "season_form",
    "stint_forecast_mae",
    "wear_table",
    "weekend_table",
]
