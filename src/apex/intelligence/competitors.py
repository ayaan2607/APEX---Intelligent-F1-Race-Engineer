"""M06 competitor profiles: what a rival is doing and is likely to do next (decision C4).

A profile keeps three kinds of statement apart, as separate types:

* :class:`Facts` are observed, or calculated from timing by a fixed rule.
* :class:`Inferences` are conclusions from those facts: corrected pace, tyre loss, traffic,
  battles and unusual pace loss. Each states what it rests on.
* :class:`Predictions` are model outputs about what has not happened yet.

What no public source shows (fuel load, engine mode, tyre sets left) is listed in
``unknown`` with the reason. An unusual pace loss is reported without a cause: damage, worn
tyres and a driver saving tyres look the same in lap times.

A profile uses only what was known at the end of the lap. The inputs are race snapshots
and feature rows, so replay and live mode can supply the same.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import polars as pl

from apex.domain.enums import PenaltyType
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.domain.events.types import EventType
from apex.intelligence.situation import Situation, situations_at
from apex.models.anomaly import AnomalyDetector
from apex.models.race_pace import RacePace
from apex.models.stop_forecast import HORIZONS, CarSituation, StopForecaster, offset_so_far
from apex.models.stop_policy import COVER_GAP_S
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.simulation.snapshot import CarState, RaceSnapshot
from apex.strategy.pit_window import PitWindow, PitWindowEvaluator

Z80 = 1.2816
ALARM_LAPS = 5
"""An alarm is shown while it is at most this many laps old."""
SERVED_FROM = 2025
"""First season in which the source publishes "penalty served" messages."""
STATUS = {"green": "green", "safety_car": "sc", "vsc": "vsc", "vsc_ending": "vsc"}
NOT_OBSERVABLE = "no public source shows it"
ALWAYS_UNKNOWN = {
    "fuel_load": NOT_OBSERVABLE,
    "engine_mode": NOT_OBSERVABLE,
    "tyre_sets_left": NOT_OBSERVABLE,
}


@dataclass(frozen=True)
class Penalty:
    """A penalty in force. ``served`` is ``None`` when that cannot be known."""

    kind: str
    seconds: int | None
    reason: str | None
    issued_utc: datetime
    served: bool | None


@dataclass(frozen=True)
class Facts:
    """Observed, or calculated from timing by a fixed rule.

    ``None`` means not observed. The race snapshot fills such gaps with assumptions for the
    simulator; those never appear here. In particular the tyre of a car in the pit lane is
    unknown until it has left.
    """

    position: int
    gap_to_focus_s: float | None
    laps_down: int
    interval_ahead_s: float | None
    compound: str | None
    tyre_age: int | None
    stops: int | None
    compounds_used: tuple[str, ...]
    two_compounds_used: bool
    in_pit_lane: bool
    penalties: tuple[Penalty, ...]


@dataclass(frozen=True)
class Inferences:
    """Conclusions from the facts.

    Attributes:
        pace_vs_focus_s: Corrected pace against the focus car (s/lap, negative = faster)
            with the same tyres and fuel; ``None`` without enough clean laps.
        pace_interval_s: 80 % interval of that.
        pace_laps: Clean laps of the rival it rests on.
        tyre_loss_s: Time lost to tyre age so far against new tyres of the same compound.
        tyre_loss_per_lap_s: Further loss expected from one more lap on them. Both come from
            the field's tyre curve, not from this car alone.
        situation: Traffic and battle.
        pace_alarm_lap: Lap of the latest unusual pace loss, if recent. No cause is implied.
        gap_estimate_s: Estimated gap to the focus car when it was not measured (lapped cars).
    """

    pace_vs_focus_s: float | None
    pace_interval_s: tuple[float, float] | None
    pace_laps: int
    tyre_loss_s: float | None
    tyre_loss_per_lap_s: float | None
    situation: Situation
    pace_alarm_lap: int | None
    gap_estimate_s: float | None = None


@dataclass(frozen=True)
class Predictions:
    """Model outputs about what has not happened yet.

    Attributes:
        stop_within: P(a stop within so many laps), by number of laps.
        any_stop: P(another stop before the flag).
        next_stop_lap: Median lap of the next stop, if it comes.
        next_stop_range: 10-90 % range of that lap.
        next_tyre: P(tyre fitted at the next stop).
        covers_undercut: P(it pits a lap after the focus car stops next lap).
        we_undercut: P(the focus car ends ahead by stopping first), best lap.
        it_undercuts: P(it ends ahead of the focus car by stopping first), best lap.
    """

    stop_within: Mapping[int, float]
    any_stop: float
    next_stop_lap: int | None
    next_stop_range: tuple[int, int] | None
    next_tyre: Mapping[str, float]
    covers_undercut: float | None = None
    we_undercut: float | None = None
    it_undercuts: float | None = None


@dataclass(frozen=True)
class CompetitorProfile:
    """One rival at the end of a lap, seen from the focus car."""

    driver_id: str
    focus: str
    lap: int
    facts: Facts
    inferences: Inferences
    predictions: Predictions
    unknown: Mapping[str, str] = field(default_factory=lambda: dict(ALWAYS_UNKNOWN))
    windows: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    """Pit windows that were evaluated: ``we_undercut``, ``we_overcut``, ``it_undercuts``."""

    def to_dict(self) -> dict[str, Any]:
        """Nested plain values, the three kinds of statement kept apart."""
        out = asdict(self)
        for penalty in out["facts"]["penalties"]:
            penalty["issued_utc"] = penalty["issued_utc"].isoformat()
        stops = out["predictions"]["stop_within"]
        out["predictions"]["stop_within"] = {str(k): v for k, v in stops.items()}
        return out


def penalties_known(
    events: Iterable[EventEnvelope], cutoff: datetime, season: int
) -> dict[str, tuple[Penalty, ...]]:
    """Penalties announced by ``cutoff``, per driver.

    A served message closes the driver's oldest open penalty of the same type, as in the
    race-state engine. Before :data:`SERVED_FROM` the source never says whether a penalty
    was served, so ``served`` is unknown rather than false.
    """
    open_value = False if season >= SERVED_FROM else None
    out: dict[str, list[Penalty]] = {}
    relevant = [
        e
        for e in events
        if e.available_at_utc <= cutoff
        and e.event_type in (EventType.PENALTY_ISSUED, EventType.PENALTY_SERVED)
    ]
    for event in sorted(relevant, key=lambda e: (e.event_time_utc, str(e.event_id))):
        mine = out.setdefault(str(event.driver_id), [])
        payload = event.payload
        if isinstance(payload, p.PenaltyIssued):
            kind = PenaltyType(payload.penalty_type).value
            mine.append(
                Penalty(kind, payload.seconds, payload.reason, event.event_time_utc, open_value)
            )
        elif isinstance(payload, p.PenaltyServed):
            wanted = None if payload.penalty_type is None else payload.penalty_type.value
            for k, penalty in enumerate(mine):
                if not penalty.served and wanted in (None, penalty.kind):
                    mine[k] = Penalty(
                        penalty.kind, penalty.seconds, penalty.reason, penalty.issued_utc, True
                    )
                    break
    return {driver: tuple(found) for driver, found in out.items()}


def pace_alarms(
    detector: AnomalyDetector, scored: pl.DataFrame, lap: int, recent: int = ALARM_LAPS
) -> dict[str, int]:
    """Latest alarm of each car if it is at most ``recent`` laps old.

    Args:
        detector: Registered anomaly detector.
        scored: The race's laps up to ``lap``, scored by the detector's pace model.
        lap: Laps completed.
        recent: Oldest alarm kept, in laps.
    """
    if scored.is_empty():
        return {}
    alarms = detector.detect(scored).filter(
        pl.col("alarm") & pl.col("lap").is_between(lap - recent, lap)
    )
    latest = alarms.group_by("driver_id").agg(pl.col("lap").max())
    return {str(d): int(n) for d, n in latest.iter_rows()}


def _tyre_loss(table: Mapping[str, Sequence[float]], car: CarState) -> tuple[float, float] | None:
    curve = table.get(car.compound)
    if curve is None:
        return None
    age = min(round(car.tyre_age), len(curve) - 2)
    return curve[age] - curve[min(1, age)], curve[age + 1] - curve[age]


def _facts(
    car: CarState, row: Mapping[str, Any], used: set[str], gap: float | None, found: Any
) -> Facts:
    """Observed values only, from the car's feature row."""
    stops, age = row["pit_stops"], row["tyre_age_laps"]
    dry = used & set(DRY_COMPOUNDS)
    return Facts(
        position=car.position,
        gap_to_focus_s=gap,
        laps_down=car.laps_down,
        interval_ahead_s=car.interval_s,
        compound=None if car.in_pit else row["compound"],
        tyre_age=None if car.in_pit or age is None else int(age),
        stops=None if stops is None else int(stops) + car.in_pit,
        compounds_used=tuple(sorted(used)),
        two_compounds_used=len(dry) >= 2 or bool(used - set(DRY_COMPOUNDS)),
        in_pit_lane=car.in_pit,
        penalties=tuple(found),
    )


def _chance(window: PitWindow | None) -> float | None:
    """Best chance over the candidate laps of a window."""
    return None if window is None else max((o.p_gain for o in window.options), default=None)


def window_summary(window: PitWindow) -> dict[str, Any]:
    """The laps of a window and the numbers of its strongest lap (``None``: no window)."""
    best = window.best
    return {
        "earliest": window.earliest,
        "strongest": window.strongest,
        "latest": window.latest,
        "p_gain": None if best is None else round(best.p_gain, 3),
        "expected_gain_s": None if best is None else round(best.expected_gain_s, 2),
        "traffic_risk": None if best is None else round(best.traffic_risk, 3),
        "response_risk": None
        if best is None or best.response_risk is None
        else round(best.response_risk, 3),
    }


def build_profiles(
    snapshot: RaceSnapshot,
    rows: pl.DataFrame,
    pace_laps: pl.DataFrame,
    focus: str,
    forecaster: StopForecaster,
    pace: RacePace,
    *,
    penalties: Mapping[str, tuple[Penalty, ...]] | None = None,
    alarms: Mapping[str, int] | None = None,
    evaluator: PitWindowEvaluator | None = None,
    undercuts_for: Collection[str] | None = None,
    overcuts: bool = False,
) -> list[CompetitorProfile]:
    """A profile of every other running car, in running order.

    Args:
        snapshot: The race at the end of the lap.
        rows: Feature rows of the race; rows after the lap are ignored.
        pace_laps: Prepared clean laps of the race; later laps are ignored.
        focus: Our car.
        forecaster: Rolls the registered stop policy forward.
        pace: Tyre curve and current pace.
        penalties: From :func:`penalties_known`.
        alarms: From :func:`pace_alarms`.
        evaluator: Pit-window evaluator; without one no undercut chances are given.
        undercuts_for: Rivals to evaluate undercuts for (default: all in reach).
        overcuts: Also evaluate overcuts against the cars ahead.

    Returns:
        Profiles. Undercut chances are given only for cars within the evaluator's gap.

    Raises:
        LookupError: if the focus car is not running.
    """
    lap = snapshot.lap
    me = snapshot.car(focus)
    known = rows.filter(pl.col("lap") <= lap + 1)
    paces = pace.current(pace_laps.filter(pl.col("lap") <= lap))
    table = pace.tyre_table(snapshot.circuit_id, snapshot.track_temp_c)
    situations = situations_at(known, lap)
    raw = {str(r["driver_id"]): r for r in known.filter(pl.col("lap") == lap + 1).to_dicts()}
    used: dict[str, set[str]] = {}
    for driver, compound in known.select("driver_id", "compound").drop_nulls().unique().rows():
        used.setdefault(str(driver), set()).add(str(compound))
    offset = offset_so_far(forecaster.policy, known, lap, snapshot.total_laps)
    ahead = set(evaluator.rivals(focus)) if evaluator else set()
    if undercuts_for is not None:
        ahead &= set(undercuts_for)
    out = []
    for car in snapshot.cars:
        if car.driver_id == focus:
            continue
        mine, theirs = paces.get(focus), paces.get(car.driver_id)
        difference = interval = None
        if mine is not None and theirs is not None and min(mine.laps, theirs.laps) >= 3:
            difference = theirs.pace_s - mine.pace_s
            half = Z80 * pace.pace_sd_s * np.sqrt(2.0)
            interval = (round(difference - half, 3), round(difference + half, 3))
        loss = None if car.in_pit else _tyre_loss(table, car)
        behind = next((c for c in snapshot.cars if c.position == car.position + 1), None)
        covered = (
            behind is not None
            and behind.in_pit
            and not car.in_pit
            and behind.interval_s is not None
            and behind.interval_s < COVER_GAP_S
        )
        forecast = forecaster.forecast(
            CarSituation(
                lap=lap,
                total_laps=snapshot.total_laps,
                compound=car.compound,
                age=car.tyre_age,
                stops=car.stops,
                need=not car.compound_rule_met,
                status=STATUS.get(snapshot.track_status, "green"),
                covered=covered,
            ),
            offset,
        )
        low, high = forecast.quantile(0.1), forecast.quantile(0.9)
        gap = round(car.race_time_s - me.race_time_s, 3)
        estimated = car.estimated_time or me.estimated_time
        near = car.driver_id in ahead
        direct = near and car.position == me.position - 1
        found: dict[str, PitWindow] = {}
        if evaluator and near:
            found["we_undercut"] = evaluator.undercut(focus, car.driver_id)
            if overcuts:
                found["we_overcut"] = evaluator.overcut(focus, car.driver_id)
        if evaluator and focus in evaluator.rivals(car.driver_id):
            found["it_undercuts"] = evaluator.undercut(car.driver_id, focus)
        out.append(
            CompetitorProfile(
                driver_id=car.driver_id,
                focus=focus,
                lap=lap,
                facts=_facts(
                    car,
                    raw[car.driver_id],
                    used.get(car.driver_id, set()),
                    None if estimated else gap,
                    (penalties or {}).get(car.driver_id, ()),
                ),
                inferences=Inferences(
                    pace_vs_focus_s=None if difference is None else round(difference, 3),
                    pace_interval_s=interval,
                    pace_laps=0 if theirs is None else theirs.laps,
                    tyre_loss_s=None if loss is None else round(loss[0], 3),
                    tyre_loss_per_lap_s=None if loss is None else round(loss[1], 4),
                    situation=situations.get(
                        car.driver_id, Situation(None, reason="no gap data for this lap")
                    ),
                    pace_alarm_lap=(alarms or {}).get(car.driver_id),
                    gap_estimate_s=gap if estimated else None,
                ),
                predictions=Predictions(
                    stop_within={h: round(forecast.within(h), 4) for h in HORIZONS},
                    any_stop=round(forecast.any_stop, 4),
                    next_stop_lap=forecast.quantile(0.5),
                    next_stop_range=None if low is None or high is None else (low, high),
                    next_tyre={k: round(v, 4) for k, v in forecast.tyre.items()},
                    covers_undercut=evaluator.response_probability(focus, car.driver_id, lap + 1)
                    if evaluator and direct
                    else None,
                    we_undercut=_chance(found.get("we_undercut")),
                    it_undercuts=_chance(found.get("it_undercuts")),
                ),
                unknown=_unknown(car, penalties, snapshot),
                windows={name: window_summary(w) for name, w in found.items()},
            )
        )
    return out


def _unknown(
    car: CarState, penalties: Mapping[str, tuple[Penalty, ...]] | None, snapshot: RaceSnapshot
) -> dict[str, str]:
    unknown = dict(ALWAYS_UNKNOWN)
    if any(x.served is None for x in (penalties or {}).get(car.driver_id, ())):
        unknown["penalty_served"] = f"not published before {SERVED_FROM}"
    if penalties is None:
        unknown["penalties"] = "no event history for this race"
    if car.in_pit:
        unknown["new_tyre"] = "the car is in the pit lane; the forecast assumes its new tyre"
    if snapshot.track_status not in STATUS:
        unknown["status_effect"] = f"track status {snapshot.track_status} treated as green"
    return unknown


__all__ = [
    "CompetitorProfile",
    "Facts",
    "Inferences",
    "Penalty",
    "Predictions",
    "build_profiles",
    "pace_alarms",
    "penalties_known",
    "window_summary",
]
