"""When a rival will stop next, and on which tyre (decision C2).

The stop policy (:mod:`apex.models.stop_policy`) gives the chance of a stop on one lap
whose track status is known. A forecast made at the end of a lap knows only the status
at that moment, so here the policy is rolled forward:

* Under green, a neutralisation may be deployed on each lap, at its historical rate;
  the first neutralised lap has its own, much higher, stop chance.
* A neutralisation in progress lasts with its historical chance per lap.
* A car that has not stopped keeps its tyres, which age one lap at a time.

That gives the chance of the first further stop on every remaining lap, and so the
chance of a stop within any number of laps. The tyre fitted comes from the policy's
frequency table.

**Learning from the race.** Cars stop earlier or later than usual depending on how the
tyres behave on the day. :func:`race_offset` moves the log-odds of every coming lap by
``log((O + k) / (E + k))``, with the stops observed and expected on the green laps run so
far by all cars; ``k`` (:data:`RACE_K`) keeps it near zero while there is little to go on.
Offsets learned from earlier races of the season, for the field or for one team, were
tried and dropped: they did not improve the forecasts of 2023-2024.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np
import polars as pl

from apex.models.protocols import StopCurve
from apex.models.stop_policy import (
    COMPOUNDS,
    LATE,
    MAX_AGE,
    MIDDLE,
    STATUSES,
    StopPolicy,
    stop_rows,
)

HORIZONS = (1, 3, 5, 10)
"""Laps ahead for which the chance of a stop is reported."""
RACE_K = 10.0
"""Chosen from 3, 10, 30 and 100 on 2023-2024: 3 scored the same but only 2024 preferred it."""
FIRST = {"sc_first": "green", "vsc_first": "green"}
"""Statuses of a lap that only become known during it -> the status known before it."""


@dataclass(frozen=True)
class NeutralRates:
    """How often neutralisations start and how long they last, per lap.

    Attributes:
        sc, vsc: Chance that one is deployed on a green lap.
        sc_stays, vsc_stays: Chance that one in progress is still on a lap later.
    """

    sc: float
    vsc: float
    sc_stays: float
    vsc_stays: float

    @classmethod
    def fit(cls, rows: pl.DataFrame) -> NeutralRates:
        """Count laps per race and status in :func:`~apex.models.stop_policy.stop_rows`."""
        laps = (
            rows.group_by("session_id", "lap")
            .agg(pl.col("status").mode().sort().first())
            .sort("session_id", "lap")
            .with_columns(after=pl.col("status").shift(-1).over("session_id"))
        )
        now, after = pl.col("status"), pl.col("after")
        green = laps.filter(now.is_in(["green", "sc_first", "vsc_first"])).height

        def stays(kind: str) -> float:
            on = laps.filter(now.is_in([kind, f"{kind}_first"]) & after.is_not_null())
            return (on.filter(pl.col("after") == kind).height + 1.0) / (on.height + 2.0)

        return cls(
            sc=(laps.filter(now == "sc_first").height + 0.5) / (green + 1.0),
            vsc=(laps.filter(now == "vsc_first").height + 0.5) / (green + 1.0),
            sc_stays=stays("sc"),
            vsc_stays=stays("vsc"),
        )


@dataclass(frozen=True)
class CarSituation:
    """What the forecast needs to know about one car at the end of a lap.

    Attributes:
        lap: Laps completed.
        total_laps: Race distance.
        compound: Dry compound fitted.
        age: Laps the set will have done at the start of the next lap.
        stops: Stops made.
        need: Whether the two-compound rule is still open.
        status: ``green``, ``sc`` or ``vsc``.
        covered: The car directly behind has just stopped.
        gap_ahead_s: Gap to the car ahead (``None``: unknown or none), kept for every
            coming lap.
    """

    lap: int
    total_laps: int
    compound: str
    age: float
    stops: int
    need: bool
    status: str = "green"
    covered: bool = False
    gap_ahead_s: float | None = None


@dataclass(frozen=True)
class StopForecast:
    """The next stop of one car.

    Attributes:
        laps: Remaining laps on which a stop is possible.
        first_stop: P(the next stop is at the end of that lap).
        tyre: P(compound fitted at the next stop), by compound.
    """

    laps: tuple[int, ...]
    first_stop: np.ndarray
    tyre: Mapping[str, float]

    def within(self, horizon: int) -> float:
        """P(a stop within the next ``horizon`` laps)."""
        return float(self.first_stop[:horizon].sum())

    @property
    def any_stop(self) -> float:
        """P(another stop before the flag)."""
        return float(self.first_stop.sum())

    def quantile(self, share: float) -> int | None:
        """Lap by which the stop has come with chance ``share``, if it comes at all."""
        if not self.laps or self.any_stop <= 0:
            return None
        cumulative = np.cumsum(self.first_stop) / self.any_stop
        index = int(np.searchsorted(cumulative, share))
        return self.laps[min(index, len(self.laps) - 1)]


def race_offset(policy: StopPolicy, race: pl.DataFrame, lap: int, k: float = RACE_K) -> float:
    """Log-odds shift learned from a race's green laps up to ``lap``.

    Args:
        policy: The stop policy whose expectations are compared.
        race: :func:`~apex.models.stop_policy.stop_rows` of the race.
        lap: Last lap used. Cars at the back finish a lap after the car a forecast is
            for, so callers pass a lap that every car has completed.
        k: Pseudo-stops that shrink the shift towards zero.

    Returns:
        The shift; 0 when no green lap is available.
    """
    seen = race.filter((pl.col("lap") <= lap) & (pl.col("status") == "green"))
    if seen.is_empty():
        return 0.0
    observed = float(seen["pits"].sum())
    return float(np.log((observed + k) / (policy.predict(seen).sum() + k)))


def offset_so_far(policy: StopPolicy, race: pl.DataFrame, lap: int, total_laps: int) -> float:
    """:func:`race_offset` at the end of ``lap`` from a race's feature rows.

    Only laps up to ``lap - 1`` count: by then every car on the lead lap has finished
    them, and whether a car that pitted came back out is known.
    """
    rows = stop_rows(race.filter(pl.col("lap") <= lap))
    return race_offset(policy, rows.with_columns(total_laps=pl.lit(total_laps)), lap - 1)


def race_curve(policy: StopPolicy, race: pl.DataFrame, lap: int, total_laps: int) -> StopCurve:
    """The policy's tables for the simulator, shifted by :func:`offset_so_far`."""
    curve = policy.curve(total_laps)
    return replace(curve, logit=curve.logit + offset_so_far(policy, race, lap, total_laps))


class StopForecaster:
    """Rolls a stop policy forward to the flag (see the module docstring)."""

    def __init__(self, policy: StopPolicy, rates: NeutralRates) -> None:
        """Use ``policy`` with the neutralisation rates of its training seasons."""
        self.policy = policy
        self.rates = rates
        self._curves: dict[int, StopCurve] = {}

    def _curve(self, total_laps: int) -> StopCurve:
        if total_laps not in self._curves:
            self._curves[total_laps] = self.policy.curve(total_laps)
        return self._curves[total_laps]

    def hazard(self, car: CarSituation, offset: float = 0.0) -> np.ndarray:
        """P(stop on each remaining lap, given none before), the last lap excluded."""
        laps = np.arange(car.lap + 1, car.total_laps)
        if laps.size == 0:
            return np.zeros(0)
        curve = self._curve(car.total_laps)
        ahead = np.arange(laps.size)
        age = np.minimum(np.round(car.age) + ahead, MAX_AGE).astype(int)
        compound = COMPOUNDS.index(car.compound)
        logit = curve.logit[:, compound, int(car.need), min(car.stops, 2), age, laps]
        logit = logit + offset
        if car.covered:
            logit[:, 0] += curve.covered
        for k in range(len(STATUSES)):
            logit[k] += self.policy.close_effect(car.gap_ahead_s, k)
        p = 1.0 / (1.0 + np.exp(-logit))
        weight = self._status_weights(car.status, laps.size)
        return np.asarray((weight * p).sum(axis=0))

    def _status_weights(self, status: str, size: int) -> np.ndarray:
        """P(track status of each coming lap), in ``STATUSES`` order."""
        r = self.rates
        g, sc, vsc, sc1, vsc1 = (STATUSES.index(s) for s in STATUSES)
        out = np.zeros((len(STATUSES), size))
        now = np.zeros(len(STATUSES))
        now[STATUSES.index(status)] = 1.0
        for k in range(size):
            if k:
                on_sc, on_vsc = now[sc] + now[sc1], now[vsc] + now[vsc1]
                now = np.zeros(len(STATUSES))
                now[sc], now[vsc] = on_sc * r.sc_stays, on_vsc * r.vsc_stays
                now[g] = 1.0 - now[sc] - now[vsc]
            # Whatever is green may be neutralised during the lap.
            free = now[g]
            now[sc1], now[vsc1] = free * r.sc, free * r.vsc
            now[g] = free * (1.0 - r.sc - r.vsc)
            out[:, k] = now
        return out

    def forecast(self, car: CarSituation, offset: float = 0.0) -> StopForecast:
        """The next stop of one car, with a :func:`race_offset` if there is one."""
        hazard = self.hazard(car, offset)
        survive = np.concatenate([[1.0], np.cumprod(1.0 - hazard)[:-1]]) if hazard.size else hazard
        first = hazard * survive
        laps = tuple(range(car.lap + 1, car.total_laps))
        return StopForecast(laps=laps, first_stop=first, tyre=self._tyre(car, laps, first))

    def _tyre(self, car: CarSituation, laps: Sequence[int], first: np.ndarray) -> dict[str, float]:
        table = np.asarray(self.policy.fitted)[COMPOUNDS.index(car.compound), int(car.need)]
        if not first.size or first.sum() <= 0:
            return {}
        left = 1.0 - np.asarray(laps) / car.total_laps
        phase = np.where(left < LATE, 2, np.where(left < MIDDLE, 1, 0))
        p = (first[:, None] * table[phase]).sum(axis=0) / first.sum()
        return {c: float(p[k]) for k, c in enumerate(COMPOUNDS)}


def situations(rows: pl.DataFrame) -> list[CarSituation]:
    """As-of situations of :func:`~apex.models.stop_policy.stop_rows` rows.

    A deployment during the coming lap is not known yet, so it counts as green.
    """
    known = rows.with_columns(pl.col("status").replace(FIRST))
    return [
        CarSituation(
            lap=r["lap"] - 1,
            total_laps=r["total_laps"],
            compound=r["compound"],
            age=r["age"],
            stops=r["stops"],
            need=r["need"],
            status=r["status"],
            covered=r["covered"],
            gap_ahead_s=r.get("gap_ahead_s"),
        )
        for r in known.iter_rows(named=True)
    ]


__all__ = [
    "HORIZONS",
    "RACE_K",
    "CarSituation",
    "NeutralRates",
    "StopForecast",
    "StopForecaster",
    "offset_so_far",
    "race_curve",
    "race_offset",
    "situations",
]
