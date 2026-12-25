"""Race snapshots and mid-race simulation setups (decisions W1 and W2).

A :class:`RaceSnapshot` is the race as known at the end of a lap: order, gaps,
tyres, stops and track status. Backtests build it from the as-of feature store
(:func:`snapshot_from_features`); the live engine will build the same object from
its race state. :func:`mid_race_setup` turns a snapshot, the cars' current pace
(M02 with its M01 tyre curve) and their remaining strategies into a
:class:`~apex.simulation.engine.RaceSetup` that simulates the rest of the race.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import numpy as np
import polars as pl

from apex.models.protocols import (
    PassCurve,
    PitLossPredictor,
    SafetyCarPredictor,
    StartPredictor,
    StopCurve,
)
from apex.models.race_pace import CarPace, RacePace
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.models.tyre_training import REFERENCE_LAP
from apex.simulation.engine import GREEN, SC, VSC, CarSetup, RaceSetup, RaceState, Stint
from apex.simulation.setup import (
    NEUTRAL_FIRST,
    NEW_SET_AGE,
    SC_CLOSING,
    Calibration,
    hazard_arrays,
)

NEUTRAL = {"safety_car": SC, "vsc": VSC, "vsc_ending": VSC}
MISSING_PACE_SD_FACTOR = 2.0
OVERDUE_LAPS = 5
"""Laps an overdue car is assumed to stay out: in 2023-24, cars past the circuit's
usual stop lap stayed out a median 5 more laps, however late they already were."""
MIN_CLEAN_LAPS = 3
"""Clean laps a car needs for its own pace estimate."""
PIT_LINE_SHARE = 0.22
"""Share of a stop's time loss already visible when the car crosses the line in the
pit lane (median over 2023-2024 stops: 4.8 of 21.9 s)."""
PRIOR_LAPS = 3.0
"""Shrinkage of a pace estimate towards the field: weight ``n / (n + PRIOR_LAPS)``."""


@dataclass(frozen=True)
class CarState:
    """One running car at the snapshot.

    Attributes:
        race_time_s: Behind the leader at the line (s); estimated for lapped cars.
        estimated_time: True when ``race_time_s`` is estimated (lapped car).
        tyre_age: Tyre age at the start of the next lap.
        stops: Pit stops made.
        in_pit: The car entered the pits on the lap just completed. ``compound``,
            ``tyre_age`` and ``stops`` then describe the car after the stop, and
            ``race_time_s`` does not yet hold most of the time lost.
    """

    driver_id: str
    position: int
    race_time_s: float
    estimated_time: bool
    laps_down: int
    compound: str
    tyre_age: float
    stops: int
    interval_s: float | None
    in_pit: bool = False
    used: tuple[str, ...] = ()
    """Compounds used so far in the race (intermediate and wet included)."""

    @property
    def compound_rule_met(self) -> bool:
        """Two dry compounds used, or a wet-weather tyre (which lifts the rule)."""
        dry = set(self.used) & set(DRY_COMPOUNDS)
        return len(dry) >= 2 or bool(set(self.used) - set(DRY_COMPOUNDS))


@dataclass(frozen=True)
class RaceSnapshot:
    """The race at the end of lap :attr:`lap` (cars in running order)."""

    session_id: str
    circuit_id: str
    lap: int
    total_laps: int
    track_status: str
    track_temp_c: float
    cars: tuple[CarState, ...]
    notes: tuple[str, ...] = field(default=())
    cutoff_utc: datetime | None = None
    """Latest information in the snapshot (the feature rows' as-of time)."""
    sc_laps: int = 0
    """Laps already run under the safety car in progress, the one it came out on included."""
    neutral_first: bool = False
    """A safety car or VSC has come out during the lap after :attr:`lap`."""

    def car(self, driver_id: str) -> CarState:
        """The car of ``driver_id``."""
        for car in self.cars:
            if car.driver_id == driver_id:
                return car
        raise LookupError(f"{driver_id} is not running at lap {self.lap}")

    def ahead_of(self, driver_id: str) -> CarState | None:
        """The car directly ahead on the road order, if any."""
        car = self.car(driver_id)
        return next((c for c in self.cars if c.position == car.position - 1), None)


def _safety_car_laps(rows: pl.DataFrame, lap: int) -> int:
    """Laps up to ``lap`` in a row at whose end most cars saw a safety car."""
    count = 0
    while lap - count >= 1:
        there = rows.filter(pl.col("lap") == lap - count + 1).sort("order_at_line")
        seen = there["track_status"].drop_nulls().to_list()
        if not seen or _usual_status(seen) != "safety_car":
            break
        count += 1
    return count


def _usual_status(statuses: Sequence[str]) -> str:
    """The status most cars saw at the line; on a tie, the one seen latest.

    ``statuses`` are in the order in which the cars crossed the line.
    """
    counts = Counter(statuses)
    most = max(counts.values(), default=0)
    return next((s for s in reversed(statuses) if counts[s] == most), "green")


def snapshot_from_features(
    rows: pl.DataFrame,
    lap: int,
    total_laps: int,
    fitted: Mapping[str, str] | None = None,
    guessed: frozenset[str] = frozenset(),
) -> RaceSnapshot:
    """The race at the end of ``lap`` from one race's feature rows.

    Feature row ``lap + 1`` of a car holds what was known when it finished ``lap``.
    Cars without such a row have retired or are not classified and are left out.

    A car that pitted on ``lap`` crosses the line in the pit lane, before its stop: the
    row still shows its old tyres. That it entered the pits is known by then (its
    in-lap is complete), so it is given new tyres here. Which compound is not known
    yet: another dry compound is assumed unless ``fitted`` names it (hindsight only).

    ``guessed`` names cars whose row is a projection (:func:`snapshot_on_time`): their
    times are marked as estimated.

    An unknown stop count is replaced by the fewest stops the compounds used so far
    allow, with a note.
    """
    now = rows.filter(pl.col("lap") == lap + 1).sort("order_at_line")
    if now.is_empty():
        raise LookupError(f"no feature rows for lap {lap + 1}")
    usual = now["recent_median_lap_ms"].cast(pl.Float64).drop_nulls().drop_nans()
    # Unknown on the first laps: a lapped car then only keeps its place in the order.
    leader_lap = float(np.median(usual.to_numpy())) / 1e3 if usual.len() else 0.0
    entered = set(
        rows.filter((pl.col("lap") == lap) & pl.col("label_is_pit_in_lap"))["driver_id"].to_list()
        if "label_is_pit_in_lap" in rows.columns
        else []
    )
    used: dict[str, set[str]] = {}
    known = rows.filter(pl.col("lap") <= lap + 1)
    for driver, compound in (
        known.select("driver_id", "compound").drop_nulls().unique().iter_rows()
    ):
        used.setdefault(str(driver), set()).add(str(compound))
    notes: list[str] = []
    if "tyre_history_doubtful" in known.columns:
        for driver in known.filter(pl.col("tyre_history_doubtful").fill_null(False))[
            "driver_id"
        ].unique(maintain_order=True):
            notes.append(f"{driver}: tyre history doubtful (a new compound without a stop)")
    if "compounds_used" in known.columns:
        # Lap features start at lap 2; this also holds the tyres of lap 1.
        history = (
            known.select("driver_id", "compounds_used")
            .explode("compounds_used", empty_as_null=True)
            .drop_nulls()
        )
        for driver, compound in history.unique().iter_rows():
            used.setdefault(str(driver), set()).add(str(compound))
    cars: list[CarState] = []
    last = 0.0
    for r in now.iter_rows(named=True):
        down = int(r["laps_down_at_line"] or 0)
        gap = r["gap_to_leader_at_line_ms"]
        estimated = r["driver_id"] in guessed or (gap is None and r["order_at_line"] != 1)
        if r["order_at_line"] == 1:
            time = 0.0
        elif gap is not None and down == 0:
            time = gap / 1e3
        else:
            time = max(last + 1.0, down * leader_lap)
            estimated = True
        last = time
        compound = r["compound"] if r["compound"] in DRY_COMPOUNDS else None
        if compound is None:
            notes.append(f"{r['driver_id']}: compound {r['compound']!r} not modelled; medium used")
        compound = compound or "medium"
        in_pit = r["driver_id"] in entered
        if in_pit:
            new = (fitted or {}).get(str(r["driver_id"]))
            if new not in DRY_COMPOUNDS:
                new = "medium" if compound == "hard" else "hard"
                notes.append(f"{r['driver_id']}: in the pits; {new} tyres assumed")
            compound = new
        fitted_so_far = used.get(str(r["driver_id"]), set())
        stops = r["pit_stops"]
        if stops is None:
            stops = max(len(fitted_so_far) - 1, 0)
            notes.append(
                f"{r['driver_id']}: stop count unknown; {stops} assumed from the compounds used"
            )
        cars.append(
            CarState(
                driver_id=str(r["driver_id"]),
                position=int(r["order_at_line"]),
                race_time_s=float(time),
                estimated_time=estimated,
                laps_down=down,
                compound=compound,
                tyre_age=NEW_SET_AGE if in_pit else float(r["tyre_age_laps"] or 1),
                stops=int(stops) + in_pit,
                interval_s=None
                if r["interval_to_ahead_at_line_ms"] is None
                else r["interval_to_ahead_at_line_ms"] / 1e3,
                in_pit=in_pit,
                used=tuple(sorted(fitted_so_far | ({compound} if in_pit else set()))),
            )
        )
    temps = now["track_temp_c"].drop_nulls()
    statuses = now["track_status"].drop_nulls()
    return RaceSnapshot(
        session_id=str(now["session_id"][0]),
        circuit_id=str(now["circuit_id"][0]),
        lap=lap,
        total_laps=total_laps,
        track_status=_usual_status(statuses.to_list()),
        track_temp_c=float(temps.median()) if temps.len() else 35.0,  # type: ignore[arg-type]
        cars=tuple(cars),
        notes=tuple(notes),
        cutoff_utc=now["cutoff_utc"].max() if "cutoff_utc" in now.columns else None,  # type: ignore[arg-type]
        sc_laps=_safety_car_laps(rows, lap),
    )


def snapshot_on_time(
    rows: pl.DataFrame,
    driver_id: str,
    total_laps: int,
    now: datetime,
    track_status: str,
    retired: frozenset[str] = frozenset(),
) -> RaceSnapshot:
    """The race as ``driver_id``'s pit wall can know it at ``now`` (decision R1).

    :func:`snapshot_from_features` describes the end of a lap, which is complete only when
    the last car has finished it, often a minute after the car that has to decide. Here a
    car that has not reached the line yet is carried forward from its last crossing: same
    gap to the leader (but never less than the time that has already passed), same tyres,
    one lap older. Such cars are named in the notes and their times marked as estimated.

    A car that has entered the pits since its last crossing counts as stopping now.

    Args:
        rows: The lap table as known at ``now``
            (:meth:`apex.features.laps.LapRowBuilder.rows_known`).
        driver_id: The car that decides. The snapshot is taken at its last completed lap.
        total_laps: Race distance.
        now: The moment of the decision.
        track_status: Track status at ``now``.
        retired: Cars known to be out.

    Raises:
        LookupError: when the car has not completed a lap or is out.
    """
    rows = rows.filter(~pl.col("driver_id").is_in(sorted(retired)))
    mine = rows.filter(pl.col("driver_id") == driver_id)
    if mine.is_empty():
        raise LookupError(f"{driver_id} is not running")
    target = int(mine["lap"].max())  # type: ignore[arg-type]
    here = rows.filter(pl.col("lap") == target).sort("order_at_line")
    there = set(here["driver_id"].to_list())
    last = (
        rows.filter(~pl.col("driver_id").is_in(sorted(there)))
        .sort("lap")
        .group_by("driver_id")
        .last()
    )
    last = last.filter(pl.col("lap") < target)
    started = min(
        (
            r["cutoff_utc"] - timedelta(milliseconds=r["gap_to_leader_at_line_ms"] or 0)
            for r in here.iter_rows(named=True)
            if r["gap_to_leader_at_line_ms"] is not None or r["order_at_line"] == 1
        ),
        default=now,
    )
    passed_ms = round((now - started).total_seconds() * 1000)
    guesses = []
    for r in last.iter_rows(named=True):
        behind = target - int(r["lap"])
        down = max(int(r["laps_down_at_line"] or 0), behind - 1)
        gap = r["gap_to_leader_at_line_ms"]
        if gap is None and r["order_at_line"] == 1:
            gap = 0
        guesses.append(
            {
                **r,
                "lap": target,
                "laps_down_at_line": down,
                "gap_to_leader_at_line_ms": None
                if gap is None or down
                else max(int(gap), passed_ms + 1),
                "tyre_age_laps": None
                if r["tyre_age_laps"] is None
                else int(r["tyre_age_laps"]) + behind,
                "label_is_pit_in_lap": None,
            }
        )
    guesses.sort(
        key=lambda r: (
            r["laps_down_at_line"],
            r["gap_to_leader_at_line_ms"] is None,
            r["gap_to_leader_at_line_ms"] or 0,
            r["order_at_line"],
            r["driver_id"],  # cars last seen on different laps can share all of this
        )
    )
    # The status at the line, before it is replaced by the status now.
    at_line = mine.filter(pl.col("lap") == target)["track_status"][0]
    ahead = here["gap_to_leader_at_line_ms"].max()
    for place, r in enumerate(guesses, start=here.height + 1):
        gap = r["gap_to_leader_at_line_ms"]
        known = gap is not None and ahead is not None
        r["interval_to_ahead_at_line_ms"] = gap - ahead if known else None
        r["order_at_line"] = place
        ahead = gap
    stopping = rows.filter(pl.col("label_is_pit_in_lap") & (pl.col("lap") >= pl.lit(target - 1)))
    entered = set(stopping["driver_id"].to_list())
    table = pl.concat([rows.filter(pl.col("lap") < target), here])
    if guesses:
        table = pl.concat([table, pl.DataFrame(guesses, schema=rows.schema)])
    table = table.with_columns(
        track_status=pl.when(pl.col("lap") == target)
        .then(pl.lit(track_status))
        .otherwise(pl.col("track_status")),
        label_is_pit_in_lap=(pl.col("lap") == target - 1) & pl.col("driver_id").is_in(entered),
    )
    # A car may not have a row for the lap before: the mark needs one.
    marked = set(table.filter(pl.col("label_is_pit_in_lap"))["driver_id"].to_list())
    lost = [
        r for r in table.filter(pl.col("lap") == target).to_dicts() if r["driver_id"] in entered
    ]
    extra = [
        {**r, "lap": target - 1, "label_is_pit_in_lap": True}
        for r in lost
        if r["driver_id"] not in marked
    ]
    if extra:
        table = pl.concat([table, pl.DataFrame(extra, schema=table.schema)])
    names = frozenset(str(r["driver_id"]) for r in guesses)
    snapshot = snapshot_from_features(table, target - 1, total_laps, None, names)
    notes = snapshot.notes
    if names:
        notes = (*notes, f"not yet at the line, carried forward: {', '.join(sorted(names))}")
    just_out = at_line == "green" and track_status in NEUTRAL
    return replace(snapshot, cutoff_utc=now, notes=notes, neutral_first=just_out)


def remaining_plan(
    car: CarState,
    plan: Sequence[Stint],
    lap: int,
    total_laps: int,
    overdue_laps: int = OVERDUE_LAPS,
) -> tuple[Stint, ...]:
    """A full-race plan cut to what is left: the current stint, then later stops.

    A stop the plan has not made yet that falls at or before ``lap`` (an overdue
    car) moves to ``lap + overdue_laps``. A car that has not stopped and would fit its
    current compound again takes another dry compound (the two-compound rule).

    A car that still needs a second dry compound and would get none from what is left
    (it stopped early for the same compound, say) fits one it has not used at its last
    planned stop; with no stop left, at the plan's last stop lap, or ``lap +
    overdue_laps`` if that has passed (decision N6).
    """
    out = [Stint(0, car.compound)]
    for stint in plan[car.stops + 1 :]:
        planned = stint.lap if stint.lap > lap else lap + overdue_laps
        next_lap = max(planned, out[-1].lap + 1)
        if next_lap >= total_laps:
            break
        compound = stint.compound
        if car.stops == 0 and len(out) == 1 and compound == car.compound:
            compound = "medium" if compound == "hard" else "hard"
        out.append(Stint(next_lap, compound))
    used = {*car.used, car.compound} & set(DRY_COMPOUNDS)
    if car.compound_rule_met or not used or any(s.compound not in used for s in out[1:]):
        return tuple(out)
    fresh = next(c for c in ("hard", "medium", "soft") if c not in used)
    if len(out) > 1:
        out[-1] = replace(out[-1], compound=fresh)
        return tuple(out)
    last = plan[-1].lap if len(plan) > 1 else 0
    stop_lap = last if last > lap else lap + overdue_laps
    if stop_lap < total_laps:
        out.append(Stint(stop_lap, fresh))
    return tuple(out)


def future_stops(
    strategies: pl.DataFrame, event_id: str, car: CarState, lap: int, total_laps: int
) -> tuple[Stint, ...]:
    """The car's real stops after ``lap`` (from :func:`apex.models.race_data.load_strategies`)."""
    rows = strategies.filter(
        (pl.col("event_id") == event_id)
        & (pl.col("driver_id") == car.driver_id)
        & (pl.col("lap") > lap)
        & (pl.col("stop") > 0)
    ).sort("lap")
    out = [Stint(0, car.compound)]
    for stop_lap, compound in rows.select("lap", "compound").iter_rows():
        if stop_lap >= total_laps or stop_lap <= out[-1].lap:
            continue
        out.append(
            Stint(int(stop_lap), compound if compound in DRY_COMPOUNDS else out[-1].compound)
        )
    return tuple(out)


def with_stop_policy(setup: RaceSetup, curve: StopCurve, focus: str | None = None) -> RaceSetup:
    """Every car but ``focus`` follows the stop policy instead of its plan."""
    cars = tuple(
        c if c.driver_id == focus else replace(c, strategy=c.strategy[:1], policy=True)
        for c in setup.cars
    )
    return replace(setup, cars=cars, stop_curve=curve)


def mid_race_setup(
    snapshot: RaceSnapshot,
    pace: RacePace,
    car_pace: Mapping[str, CarPace],
    plans: Mapping[str, tuple[Stint, ...]],
    calibration: Calibration,
    pit: PitLossPredictor,
    hazard: SafetyCarPredictor,
    pass_curve: PassCurve,
    start: StartPredictor,
    horizon: int | None = None,
    stop_spread: tuple[float, float] | None = None,
) -> RaceSetup:
    """A setup that simulates from the snapshot to lap ``horizon`` (default: the flag).

    Args:
        snapshot: The race now.
        pace: Tyre curve and pace spread.
        car_pace: Current corrected pace per car (:meth:`RacePace.current`). A car
            with fewer than :data:`MIN_CLEAN_LAPS` clean laps gets the field median
            and twice the spread; other estimates are shrunk towards the field
            median with weight ``n / (n + PRIOR_LAPS)``.
        plans: Each car's remaining plan (:func:`remaining_plan`,
            :func:`future_stops`); a car without one makes no further stop.
        calibration: Lap noise, SC/VSC lengths and lap factors, retirement rate.
        pit: Pit-loss model.
        hazard: Safety-car hazard model.
        pass_curve: Overtaking curve of the circuit.
        start: Start model (unused mid-race, but part of a setup).
        horizon: Last lap to simulate.
        stop_spread: 10 % and 90 % quantiles of one stop around the mean loss
            (:func:`apex.models.pit_loss.lane_spread`); default: the pit-loss
            model's interval, which also holds the uncertainty of the circuit's
            level that every car shares.
    """
    laps = min(horizon or snapshot.total_laps, snapshot.total_laps)
    usable = {
        d: p for d, p in car_pace.items() if p.laps >= MIN_CLEAN_LAPS and np.isfinite(p.pace_s)
    }
    known = [usable[c.driver_id].pace_s for c in snapshot.cars if c.driver_id in usable]
    base = float(np.median(known)) if known else 90.0
    sd_pct = 100.0 * pace.pace_sd_s / base
    cars = []
    notes = list(snapshot.notes)
    for car in snapshot.cars:
        estimate = usable.get(car.driver_id)
        if estimate is None:
            notes.append(f"{car.driver_id}: too few clean laps; field median pace used")
        weight = 0.0 if estimate is None else estimate.laps / (estimate.laps + PRIOR_LAPS)
        cars.append(
            CarSetup(
                driver_id=car.driver_id,
                grid=car.position,
                pace_pct=0.0
                if estimate is None
                else weight * 100.0 * (estimate.pace_s / base - 1.0),
                pace_sd_pct=sd_pct * (MISSING_PACE_SD_FACTOR if estimate is None else 1.0),
                form_rank=float(car.position),
                strategy=plans.get(car.driver_id, (Stint(0, car.compound),)),
                second_compound=car.compound_rule_met,
            )
        )
    neutral = NEUTRAL.get(snapshot.track_status, GREEN)
    green = pit.pit_loss(snapshot.circuit_id, neutralised=False)
    quiet = pit.pit_loss(snapshot.circuit_id, neutralised=True, kind="safety_car")
    vsc = pit.pit_loss(snapshot.circuit_id, neutralised=True, kind="vsc")
    low, high = green.intervals.get(0.8, (green.mean_s - 2.0, green.mean_s + 5.0))
    if stop_spread is not None:
        low, high = green.mean_s + stop_spread[0], green.mean_s + stop_spread[1]
    h_green, h_restart, share = hazard_arrays(hazard, snapshot.circuit_id, snapshot.total_laps)
    current = {GREEN: green, VSC: vsc}.get(neutral, quiet)
    pending = (1.0 - PIT_LINE_SHARE) * current.mean_s
    state = RaceState(
        lap=snapshot.lap,
        race_time_s=tuple(c.race_time_s + (pending if c.in_pit else 0.0) for c in snapshot.cars),
        tyre_age=tuple(c.tyre_age for c in snapshot.cars),
        stops=tuple(c.stops for c in snapshot.cars),
        neutral=neutral,
        # The remaining length of a neutralisation in progress is not known: one
        # more lap is assumed, and the hazard model takes over after it.
        neutral_laps=1 if neutral != GREEN else 0,
        laps_since_neutral=0 if neutral != GREEN else 999,
        sc_laps=snapshot.sc_laps if neutral == SC else 0,
        neutral_first=NEUTRAL_FIRST and snapshot.neutral_first and neutral != GREEN,
    )
    return RaceSetup(
        event_id=snapshot.session_id[:7],
        circuit_id=snapshot.circuit_id,
        laps=laps,
        base_lap_s=base,
        lap1_s=base,
        cars=tuple(cars),
        compound_offset={},
        wear={},
        wear_sd={},
        fuel_s=pace.fuel_per_lap(snapshot.circuit_id, snapshot.track_temp_c),
        ref_age=0.0,
        ref_lap=float(REFERENCE_LAP),
        lap_noise_s=calibration.lap_noise_s,
        pit_loss_s=green.mean_s,
        pit_low_s=low,
        pit_high_s=high,
        pit_neutral_factor=quiet.mean_s / green.mean_s if green.mean_s > 0 else 0.6,
        pit_vsc_factor=vsc.mean_s / green.mean_s if green.mean_s > 0 else None,
        hazard_green=h_green,
        hazard_restart=h_restart,
        sc_share=share,
        sc_durations=tuple(calibration.sc_durations),
        vsc_durations=tuple(calibration.vsc_durations),
        pass_curve=pass_curve,
        start=start,
        lap1_gaps_s=(0.0,),
        retire_per_lap=calibration.retire_per_lap,
        sc_lap_factor=calibration.sc_lap_factor,
        vsc_lap_factor=calibration.vsc_lap_factor,
        sc_closing=SC_CLOSING,
        new_set_age=NEW_SET_AGE,
        state=state,
        tyre_table=pace.tyre_table(snapshot.circuit_id, snapshot.track_temp_c),
        notes=tuple(notes),
    )


__all__ = [
    "CarState",
    "RaceSnapshot",
    "future_stops",
    "mid_race_setup",
    "remaining_plan",
    "snapshot_from_features",
    "snapshot_on_time",
    "with_stop_policy",
]
