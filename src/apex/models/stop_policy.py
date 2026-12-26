"""Stop policy: the chance a car pits on the next lap, and what it fits (decision X1).

It replaces fixed plans for rivals in a mid-race simulation and lets cars react to
safety cars. Everything a prediction uses is known at the start of the lap: tyre
compound and age, stops made, whether the two-compound rule is still open, race
distance, track status, and whether the car directly behind (within
:data:`COVER_GAP_S`) pitted on the lap before.

* ``rate``: the stop rate per track status (the baseline).
* ``logistic``: a ridge logistic regression on :data:`TERMS` (hinges of tyre age and
  of race distance left).

Circuit terms (the circuit's usual stop laps, its number of stops, shrunk offsets)
were tried and dropped: with one or two earlier races per circuit they did not
improve the prediction of a season left out.

**Track status.** The simulator lets a car react from the lap after a deployment. In
reality many cars stop on the deployment lap itself. Laps on which a neutralisation
was deployed therefore form their own status (``sc_first``, ``vsc_first``), which
the simulator applies to its first neutralised lap. A green lap is one that stayed
green throughout.

**What is fitted** is a frequency table of the next compound given the current one,
whether another compound is still needed and the distance left.

A car does not stop on the lap after a stop: that lap is left out of the fit and the
simulator never stops a car on it. Races for which OpenF1 has no pit records (the
first six of 2023) are left out: there "no stop" is missing data, not an observation.
Red-flag laps, wet races, cars on wet tyres, in-laps of cars that retired in the
pits and cars whose tyre history is doubtful (a new compound without a stop) are left
out.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
import polars as pl

from apex.features.laps import PitSource
from apex.models.protocols import StopCurve
from apex.models.response import binary_report
from apex.models.safety_car import logistic_fit
from apex.models.undercut_data import wet_sessions
from apex.models.validation import grouped_folds

KINDS = ("rate", "logistic")
COMPOUNDS = ("hard", "medium", "soft")
STATUSES = ("green", "sc", "vsc", "sc_first", "vsc_first")
COVER_GAP_S = 5.0
MAX_AGE = 70
LATE, MIDDLE = 0.25, 0.5
"""Share of the race left below which a compound choice is late or middle."""
TERMS = (
    "intercept",
    "medium",
    "soft",
    "age",
    "age_10",
    "age_20",
    "age_30",
    "medium_age",
    "soft_age",
    "stops_1",
    "stops_2",
    "need",
    "left_30",
    "left_15",
    "left_5",
    "need_left_30",
    "need_left_15",
    "sc",
    "vsc",
    "sc_first",
    "vsc_first",
    "neutral_age",
    "neutral_fresh",
    "neutral_late",
    "neutral_need",
    "covered",
)
FIRST_TERMS = ("first_age", "first_fresh", "first_late", "first_need")
"""Extra terms of :attr:`StopPolicy.first`: first laps of a neutralisation on their own."""
SC_SHIFT = True
"""Default of :attr:`StopPolicy.sc_shift`. On since ``stop_policy`` v4: every target frozen
before scoring was met (decision X14, ``docs/models/stop-forecast.md``)."""
NEW_SET_LAPS = 5
"""Oldest set that counts as nearly new for :attr:`StopPolicy.sc_shift`."""
GAPS = ("none", "green", "all")
"""Where the close-racing terms apply (``docs/models/close-racing.md``).
"""
CLOSE_TERMS = ("close_1", "close_2")
"""Gap to the car ahead below 1 s, and from 1 to 2 s.
"""
CORRECTIONS = ("present", "calibrated", "patient", "both")
"""Corrections of the log-odds (``docs/models/stop-forecast.md``)."""
NO_CORRECTION = (0.0, 1.0, 0.0)
EPS = 1e-6


def stop_rows(features: pl.DataFrame) -> pl.DataFrame:
    """One row per car and racing lap with the state before it and whether it pitted.

    Races whose stops are only inferred (no pit records) are left out.
    """
    rows = features.filter(
        (pl.col("session_type") == "R") & (pl.col("pit_source") == PitSource.RECORDED.value)
    )
    rows = rows.filter(~pl.col("session_id").is_in(wet_sessions(rows)))
    rows = rows.sort("session_id", "driver_id", "lap")
    car = ["session_id", "driver_id"]
    used = pl.concat_list(pl.col("compounds_used"), pl.col("compound"))
    rows = rows.with_columns(
        total_laps=pl.col("lap").max().over("session_id"),
        next_lap=pl.col("lap").shift(-1).over(car),
        after_stop=pl.col("label_is_pit_in_lap").shift(1).over(car).fill_null(False),
        # Two dry compounds, or a wet-weather tyre: completed a lap on (lap 1 included) or
        # fitted now.
        rule_met=(used.list.set_intersection(list(COMPOUNDS)).list.len() >= 2)
        | (used.list.set_difference(list(COMPOUNDS)).list.len() > 0),
    )
    behind = rows.select(
        "session_id",
        "lap",
        (pl.col("order_at_line") - 1).alias("order_at_line"),
        (
            pl.col("label_is_pit_in_lap")
            & (pl.col("interval_to_ahead_at_line_ms") < COVER_GAP_S * 1000)
        ).alias("behind_pits"),
    ).unique(["session_id", "lap", "order_at_line"])
    rows = (
        rows.join(behind, on=["session_id", "lap", "order_at_line"], how="left")
        .sort("session_id", "driver_id", "lap")
        .with_columns(
            covered=(pl.col("behind_pits").fill_null(False) & ~pl.col("label_is_pit_in_lap"))
            .shift(1)
            .over(car)
            .fill_null(False)
        )
    )
    worst = pl.col("label_track_status_worst")
    status = (
        pl.when(pl.col("track_status") == "safety_car")
        .then(pl.lit("sc"))
        .when(pl.col("track_status").is_in(["vsc", "vsc_ending"]))
        .then(pl.lit("vsc"))
        .when((pl.col("track_status") == "green") & (worst == "safety_car"))
        .then(pl.lit("sc_first"))
        .when((pl.col("track_status") == "green") & worst.is_in(["vsc", "vsc_ending"]))
        .then(pl.lit("vsc_first"))
        .when((pl.col("track_status") == "green") & (worst == "green"))
        .then(pl.lit("green"))
        .otherwise(None)
    )
    return (
        rows.with_columns(
            status=status,
            event_id=pl.col("session_id").str.slice(0, 7),
            pits=pl.col("label_is_pit_in_lap"),
            need=~pl.col("rule_met").fill_null(False),
            next_compound=pl.col("label_compound").shift(-1).over(car),
        )
        .filter(
            pl.col("status").is_not_null()
            & pl.col("compound").is_in(list(COMPOUNDS))
            & pl.col("tyre_age_laps").is_not_null()
            & pl.col("pits").is_not_null()
            & ~pl.col("after_stop")
            # Which tyres were used is unsure, so is whether the rule is still open.
            & ~pl.col("tyre_history_doubtful").fill_null(False)
            & (pl.col("lap") >= 2)
            & (pl.col("lap") < pl.col("total_laps"))
            # A car that pits and never comes back retired; it did not choose a stop.
            & ~(pl.col("pits") & pl.col("next_lap").is_null())
        )
        .select(
            "session_id",
            "event_id",
            "season",
            "circuit_id",
            "driver_id",
            "lap",
            "total_laps",
            "compound",
            pl.col("tyre_age_laps").cast(pl.Float64).alias("age"),
            pl.col("pit_stops").cast(pl.Int64).alias("stops"),
            (pl.col("interval_to_ahead_at_line_ms") / 1000.0).alias("gap_ahead_s"),
            "need",
            "status",
            "covered",
            "pits",
            "next_compound",
        )
    )


def _design(
    compound: np.ndarray,
    age: np.ndarray,
    stops: np.ndarray,
    need: np.ndarray,
    status: np.ndarray,
    left: np.ndarray,
    covered: np.ndarray,
) -> np.ndarray:
    """Design matrix in :data:`TERMS` order from indices and shares of the race."""
    a = np.minimum(age, MAX_AGE) / 10.0
    medium, soft = (compound == 1).astype(float), (compound == 2).astype(float)
    neutral = (status > 0).astype(float)
    late30, late15 = np.maximum(0.0, 0.30 - left) * 10, np.maximum(0.0, 0.15 - left) * 10
    return np.column_stack(
        [
            np.ones(age.size),
            medium,
            soft,
            a,
            np.maximum(0.0, a - 1.0),
            np.maximum(0.0, a - 2.0),
            np.maximum(0.0, a - 3.0),
            medium * a,
            soft * a,
            (stops >= 1).astype(float),
            (stops >= 2).astype(float),
            need,
            late30,
            late15,
            np.maximum(0.0, 0.05 - left) * 10,
            need * late30,
            need * late15,
            (status == 1).astype(float),
            (status == 2).astype(float),
            (status == 3).astype(float),
            (status == 4).astype(float),
            neutral * a,
            neutral * np.maximum(0.0, 0.8 - a),
            neutral * late30,
            neutral * need,
            covered,
        ]
    )


def _first_design(
    age: np.ndarray, need: np.ndarray, status: np.ndarray, left: np.ndarray
) -> np.ndarray:
    """:data:`FIRST_TERMS` of each row."""
    a = np.minimum(age, MAX_AGE) / 10.0
    first = (status >= 3).astype(float)
    late = np.maximum(0.0, 0.30 - left) * 10
    return np.column_stack(
        [first * a, first * np.maximum(0.0, 0.8 - a), first * late, first * need]
    )


def _shift_design(age: np.ndarray, status: np.ndarray) -> np.ndarray:
    """First safety-car laps on a nearly new set, and on an older one."""
    first, new = status == STATUSES.index("sc_first"), age <= NEW_SET_LAPS
    return np.column_stack([first & new, first & ~new]).astype(float)


def close_design(gap: np.ndarray, status: np.ndarray, where: str) -> np.ndarray:
    """:data:`CLOSE_TERMS` of each row; an unknown gap (NaN) counts as far."""
    on = np.ones(gap.size) if where == "all" else (status == 0).astype(float)
    known = np.nan_to_num(gap, nan=np.inf)
    return np.column_stack([on * (known < 1.0), on * ((known >= 1.0) & (known < 2.0))])


@dataclass
class StopPolicy:
    """Stop probability per lap and next-compound table (see the module docstring).

    Attributes:
        kind: ``rate`` or ``logistic``.
        l2: Ridge penalty.
        rates: Stop rate per status, in :data:`STATUSES` order.
        coef: Coefficients in :data:`TERMS` order.
        fitted: ``P(next compound)`` indexed ``[current][need][phase][next]`` with
            phase early, middle, late.
        first: Fit :data:`FIRST_TERMS` too.
        sc_shift: Shift the log-odds on the first lap of a safety car, one value for sets of
            at most :data:`NEW_SET_LAPS` laps and one for older ones. Fitted on top of the
            finished model, so no other lap changes.
        shifts: The two fitted values (empty without ``sc_shift``); 0 for a group in which no
            car stopped or every car did.
        gap: Where :data:`CLOSE_TERMS` apply, one of :data:`GAPS` (``none``: not fitted).
        correction: ``(a, b, c)`` of the corrected log-odds ``a + b z - c log(1 + H)``, with
            ``H`` the hazards passed since the tyres were fitted (:meth:`passed`).
    """

    kind: str = "logistic"
    l2: float = 1.0
    rates: list[float] = field(default_factory=list)
    coef: list[float] = field(default_factory=list)
    fitted: list[Any] = field(default_factory=list)
    seasons: tuple[int, ...] = ()
    first: bool = False
    sc_shift: bool = field(default_factory=lambda: SC_SHIFT)
    shifts: list[float] = field(default_factory=list)
    gap: str = "none"
    correction: tuple[float, float, float] = NO_CORRECTION
    _waits: dict[int, np.ndarray] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        """Reject an unknown kind."""
        if self.kind not in KINDS:
            raise ValueError(f"unknown stop policy {self.kind!r}")
        if self.gap not in GAPS:
            raise ValueError(f"unknown gap use {self.gap!r}")

    def fit(self, rows: pl.DataFrame) -> StopPolicy:
        """Fit on :func:`stop_rows`."""
        self._waits = {}
        y = rows["pits"].to_numpy().astype(float)
        if y.sum() == 0:
            raise ValueError("no stops to fit")
        status = _codes(rows["status"], STATUSES)
        self.rates = [
            float((y[status == k].sum() + y.mean()) / ((status == k).sum() + 1.0))
            for k in range(len(STATUSES))
        ]
        stops = rows.filter(pl.col("pits")).with_columns(
            share=pl.col("lap") / pl.col("total_laps")
        )
        self.fitted = _compound_table(stops)
        self.seasons = tuple(sorted(int(s) for s in rows["season"].unique().to_list()))
        if self.kind == "logistic":
            x = self._matrix(rows)
            self.coef = logistic_fit(x, y, np.zeros(y.size), self.l2).tolist()
            self.shifts = self._fit_shifts(rows, x, y, status) if self.sc_shift else []
        return self

    def _fit_shifts(
        self, rows: pl.DataFrame, x: np.ndarray, y: np.ndarray, status: np.ndarray
    ) -> list[float]:
        """The two values of :attr:`shifts`; 0 for a group the rows say too little about."""
        on = status == STATUSES.index("sc_first")
        design = _shift_design(rows["age"].to_numpy(), status)[on]
        # Without both stops and non-stops a group has no finite best value.
        stops, cars = design.T @ y[on], design.sum(axis=0)
        known = (stops > 0) & (stops < cars)
        if not known.any():
            return []
        shifts = np.zeros(design.shape[1])
        used = design[:, known].any(axis=1)
        fixed = x[on][used] @ np.asarray(self.coef)
        shifts[known] = logistic_fit(design[np.ix_(used, known)], y[on][used], fixed, self.l2)
        return [float(v) for v in shifts]

    def _terms(
        self,
        compound: np.ndarray,
        age: np.ndarray,
        stops: np.ndarray,
        need: np.ndarray,
        status: np.ndarray,
        left: np.ndarray,
        covered: np.ndarray,
    ) -> np.ndarray:
        x = _design(compound, age, stops, need, status, left, covered)
        return np.hstack([x, _first_design(age, need, status, left)]) if self.first else x

    def close_effect(self, gap: float | None, status: int) -> float:
        """Log-odds added for a car ``gap`` s behind the next car under ``status``."""
        if self.gap == "none" or self.kind == "rate":
            return 0.0
        x = close_design(np.array([np.nan if gap is None else gap]), np.array([status]), self.gap)
        return float(x[0] @ np.asarray(self.coef[-len(CLOSE_TERMS) :]))

    def _matrix(self, rows: pl.DataFrame) -> np.ndarray:
        x = self._base(rows)
        if self.gap == "none":
            return x
        gap = rows["gap_ahead_s"].cast(pl.Float64).fill_null(np.nan).to_numpy()
        return np.hstack([x, close_design(gap, _codes(rows["status"], STATUSES), self.gap)])

    def _base(self, rows: pl.DataFrame) -> np.ndarray:
        return self._terms(
            _codes(rows["compound"], COMPOUNDS),
            rows["age"].to_numpy(),
            rows["stops"].to_numpy(),
            rows["need"].to_numpy().astype(float),
            _codes(rows["status"], STATUSES),
            1.0 - (rows["lap"] / rows["total_laps"]).to_numpy(),
            rows["covered"].to_numpy().astype(float),
        )

    def _tables(self, total_laps: int) -> np.ndarray:
        """Uncorrected log-odds ``[status, compound, need, stops, age, lap]``."""
        shape = (len(STATUSES), len(COMPOUNDS), 2, 3, MAX_AGE + 1, total_laps + 1)
        status, compound, need, stops, age, lap = (
            g.ravel() for g in np.meshgrid(*(np.arange(n) for n in shape), indexing="ij")
        )
        if self.kind == "rate":
            p = np.clip(np.asarray(self.rates)[status], EPS, 1 - EPS)
            return np.asarray(np.log(p / (1 - p)).reshape(shape))
        x = self._terms(
            compound,
            age.astype(float),
            stops,
            need.astype(float),
            status,
            1.0 - lap / total_laps,
            np.zeros(age.size),
        )
        # A car far from the one ahead: the close-racing terms add nothing.
        z = x @ np.asarray(self.coef)[: x.shape[1]]
        if self.shifts:
            z = z + _shift_design(age, status) @ np.asarray(self.shifts)
        return np.asarray(z.reshape(shape))

    @staticmethod
    def _passed(tables: np.ndarray) -> np.ndarray:
        hazard: np.ndarray = np.log1p(np.exp(tables[0]))
        out: np.ndarray = np.zeros(hazard.shape)
        # One lap earlier the tyres were one lap younger; fitted tyres start at age 1.
        for age in range(2, hazard.shape[-2]):
            out[..., age, 1:] = out[..., age - 1, :-1] + hazard[..., age - 1, :-1]
        return out

    def passed(self, rows: pl.DataFrame) -> np.ndarray:
        """Sum of the green-lap stop hazards each car has passed on its tyres (``H``)."""
        out = np.zeros(rows.height)
        total = rows["total_laps"].to_numpy()
        index = (
            _codes(rows["compound"], COMPOUNDS),
            rows["need"].to_numpy().astype(int),
            np.minimum(rows["stops"].to_numpy(), 2).astype(int),
            np.clip(np.round(rows["age"].to_numpy()), 0, MAX_AGE).astype(int),
            rows["lap"].to_numpy().astype(int),
        )
        for laps in np.unique(total):
            at = total == laps
            if int(laps) not in self._waits:
                self._waits[int(laps)] = self._passed(self._tables(int(laps)))
            table = self._waits[int(laps)]
            out[at] = table[tuple(i[at] for i in index)]
        return out

    def correct(self, rows: pl.DataFrame, version: str, folds: int = 5) -> StopPolicy:
        """This fitted policy with a correction learned on ``rows``, races left out in turn."""
        if version not in CORRECTIONS:
            raise ValueError(f"unknown correction {version!r}")
        if version == "present":
            return replace(self, correction=NO_CORRECTION)
        odds, passed, pits = [], [], []
        for fold in grouped_folds(rows["event_id"].to_list(), folds):
            held = rows.filter(pl.col("event_id").is_in(fold))
            other = StopPolicy(
                self.kind, self.l2, first=self.first, sc_shift=self.sc_shift, gap=self.gap
            )
            other.fit(rows.filter(~pl.col("event_id").is_in(fold)))
            p = np.clip(other.predict(held), EPS, 1 - EPS)
            odds.append(np.log(p / (1 - p)))
            passed.append(np.log1p(other.passed(held)))
            pits.append(held["pits"].to_numpy().astype(float))
        fitted = fit_correction(
            np.concatenate(odds),
            np.concatenate(passed),
            np.concatenate(pits),
            slope=version != "patient",
            wait=version != "calibrated",
        )
        return replace(self, correction=fitted)

    def predict(self, rows: pl.DataFrame) -> np.ndarray:
        """P(pits on the lap) per row."""
        if self.kind == "rate":
            rates = np.asarray(self.rates, dtype=np.float64)
            return np.asarray(rates[_codes(rows["status"], STATUSES)], dtype=np.float64)
        z = self._matrix(rows) @ np.asarray(self.coef)
        if self.shifts:
            status = _codes(rows["status"], STATUSES)
            z = z + _shift_design(rows["age"].to_numpy(), status) @ np.asarray(self.shifts)
        if self.correction != NO_CORRECTION:
            a, b, c = self.correction
            z = a + b * z - c * np.log1p(self.passed(rows))
        return np.asarray(1.0 / (1.0 + np.exp(-z)), dtype=np.float64)

    def curve(self, total_laps: int) -> StopCurve:
        """The policy of one race as lookup tables for the simulator."""
        logit = self._tables(total_laps)
        covered = 0.0 if self.kind == "rate" else self.coef[TERMS.index("covered")]
        if self.correction != NO_CORRECTION:
            a, b, c = self.correction
            logit, covered = a + b * logit - c * np.log1p(self._passed(logit)), b * covered
        return StopCurve(
            logit=logit,
            covered=float(covered),
            cover_gap_s=COVER_GAP_S,
            compounds=COMPOUNDS,
            next_compound=np.asarray(self.fitted, dtype=np.float64),
            phase_shares=(MIDDLE, LATE),
        )

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready parameters."""
        extra: dict[str, Any] = {}
        if self.first or self.correction != NO_CORRECTION or self.gap != "none":
            extra = {"first": self.first, "gap": self.gap, "correction": list(self.correction)}
        if self.sc_shift:
            extra |= {"sc_shift": True, "shifts": self.shifts}
        return {
            **extra,
            "kind": self.kind,
            "l2": self.l2,
            "terms": list(TERMS),
            "statuses": list(STATUSES),
            "compounds": list(COMPOUNDS),
            "rates": self.rates,
            "coef": self.coef,
            "fitted": self.fitted,
            "seasons": list(self.seasons),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StopPolicy:
        """Inverse of :meth:`to_dict`."""
        if list(data["terms"]) != list(TERMS) or list(data["statuses"]) != list(STATUSES):
            raise ValueError("the stored stop policy uses other terms")
        return cls(
            kind=data["kind"],
            l2=float(data["l2"]),
            rates=list(data["rates"]),
            coef=list(data["coef"]),
            fitted=data["fitted"],
            seasons=tuple(int(s) for s in data["seasons"]),
            first=bool(data.get("first", False)),
            sc_shift=bool(data.get("sc_shift", False)),
            shifts=list(data.get("shifts", [])),
            gap=str(data.get("gap", "none")),
            correction=tuple(data.get("correction", NO_CORRECTION)),
        )


def fit_correction(
    odds: np.ndarray, waited: np.ndarray, pits: np.ndarray, slope: bool, wait: bool
) -> tuple[float, float, float]:
    """``(a, b, c)`` by maximum likelihood; ``b`` stays 1 without ``slope``, ``c`` is >= 0."""
    columns = [np.ones(odds.size)]
    columns += [odds] if slope else []
    columns += [-waited] if wait else []
    offset = np.zeros(odds.size) if slope else odds
    found = [float(v) for v in logistic_fit(np.column_stack(columns), pits, offset, 1e-3)]
    if wait and found[-1] < 0:
        return fit_correction(odds, waited, pits, slope, wait=False)
    return found[0], found[1] if slope else 1.0, found[-1] if wait else 0.0


def _codes(values: pl.Series, names: Sequence[str]) -> np.ndarray:
    index = {n: i for i, n in enumerate(names)}
    return np.array([index[v] for v in values.to_list()], dtype=np.int64)


def _compound_table(stops: pl.DataFrame) -> list[Any]:
    """Smoothed frequencies of the compound fitted (see :class:`StopPolicy`)."""
    counts = np.ones((3, 2, 3, 3)) * 0.5
    known = stops.filter(pl.col("next_compound").is_in(list(COMPOUNDS)))
    for current, need, share, after in known.select(
        "compound", "need", "share", "next_compound"
    ).iter_rows():
        left = 1.0 - share
        phase = 2 if left < LATE else 1 if left < MIDDLE else 0
        counts[COMPOUNDS.index(current), int(need), phase, COMPOUNDS.index(after)] += 1
    for c in range(3):
        # The two-compound rule is still open: refitting the same compound is left
        # to a later stop, which the simulator cannot promise, so it is excluded.
        counts[c, 1, :, c] = 0.0
    table: list[Any] = (counts / counts.sum(axis=-1, keepdims=True)).tolist()
    return table


def evaluate_stop_policy(
    rows: pl.DataFrame, selection: Sequence[str], test: Sequence[str], folds: int = 5
) -> dict[str, Any]:
    """Race-grouped CV on ``selection`` events, forward test on ``test`` events."""
    train = rows.filter(pl.col("event_id").is_in(list(selection)))
    held = rows.filter(pl.col("event_id").is_in(list(test)))
    parts: dict[str, list[np.ndarray]] = {k: [] for k in KINDS}
    outcomes, statuses = [], []
    for fold in grouped_folds(train["event_id"].to_list(), folds):
        fit = train.filter(~pl.col("event_id").is_in(fold))
        score = train.filter(pl.col("event_id").is_in(fold))
        outcomes.append(score["pits"].to_numpy().astype(float))
        statuses.append(score["status"].to_numpy())
        for kind in KINDS:
            parts[kind].append(StopPolicy(kind).fit(fit).predict(score))
    y, status = np.concatenate(outcomes), np.concatenate(statuses)
    cv = {k: _report(y, np.concatenate(v), status) for k, v in parts.items()}
    forward = {}
    if held.height:
        real = held["pits"].to_numpy().astype(float)
        for kind in KINDS:
            p = StopPolicy(kind).fit(train).predict(held)
            forward[kind] = _report(real, p, held["status"].to_numpy())
    chosen = min(KINDS, key=lambda k: (cv[k]["log_loss"], k != "rate"))
    return {"cv": cv, "forward": forward, "chosen": chosen}


def _report(y: np.ndarray, p: np.ndarray, status: np.ndarray) -> dict[str, Any]:
    out = binary_report(y, p)
    out["by_status"] = {
        name: {
            "n": int((status == name).sum()),
            "observed": round(float(y[status == name].mean()), 4),
            "predicted": round(float(p[status == name].mean()), 4),
        }
        for name in STATUSES
        if (status == name).any()
    }
    return out


__all__ = [
    "COMPOUNDS",
    "CORRECTIONS",
    "KINDS",
    "STATUSES",
    "TERMS",
    "StopPolicy",
    "evaluate_stop_policy",
    "stop_rows",
]
