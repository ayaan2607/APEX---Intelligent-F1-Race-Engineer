"""Per-lap feature set ``lap``: what was known about a car when it started a lap.

One row per driver and lap ``n >= 2`` of a race or sprint. The row's **cutoff** is
the moment the driver's lap ``n - 1`` completion became available: the start of
lap ``n``. Every feature comes from the race state built from exactly the events
available at the cutoff (:func:`features_as_of` is the definition;
:class:`LapRowBuilder` computes the same rows incrementally in one pass).

Columns have one role each (see :data:`COLUMNS`):

* ``key`` and ``meta``: identity, static context (season, circuit, team) and the
  cutoff itself.
* ``feature``: known at the cutoff. Safe as model inputs.
* ``target``: what happened on lap ``n`` (its lap and sector times).
* ``label``: also only known after the lap (pit in/out lap, tyre and track status
  during the lap). For filtering and analysis, never model inputs.

Leakage guard: every observed or derived value a feature uses carries the time it
became known; if any is later than the cutoff, extraction raises
:class:`LeakageError`. ``features_as_of_utc`` records the latest such time.

Unknown values are null. ``unknown`` lists ``column:reason`` for each null feature
(known at the cutoff); ``label_unknown`` does the same for targets and labels, which
are only known later. Nothing is filled in.

Some sessions have no pit records at all (OpenF1 gives none for the first six races of
2023). That is missing data, not a race without stops: there the in-lap label and the
stop count come from the source's out-lap flags and ``pit_source`` says ``inferred``.

Lap 1 has no row: there is no completed lap before it to define a cutoff, and a
standing start is a different problem (StartModel, ARCHITECTURE §4).
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import groupby
from typing import Any

from apex.domain.enums import TrackStatus
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.domain.events.types import EventType
from apex.domain.values import Derived, Observed, Unknown
from apex.racestate import EngineConfig, RaceStateEngine, apply, initial_state, order_key
from apex.racestate.derive import safety_car_start_pending, track_status_after
from apex.racestate.state import CarState, RaceControlEntry, RaceState

FEATURE_SET = "lap"
# 2: track status recognises starts and restarts behind the safety car (laps run
# behind it were labelled green in version 1; decision T6).
# 3: sessions without pit records take stops from the out-lap flags, marked in
# pit_source (version 2 reported "no stop" there; decision X8).
# 4: stints that OpenF1 dates one lap early begin on their out-lap (nine races;
# decision X9). Same columns; the events, not this module, changed.
# 5: track status reads race control's wordings of 2026: VSC DEPLOYED, red flags without
# a flag field, SAFETY CAR LIGHTS ON; and laps to the grid before a standing restart count
# as laps behind the safety car; a green lap before an out-lap is an in-lap even without a
# pit record (decision N2).
VERSION = 7
"""Bump when a column's meaning or computation changes."""

GRID_AHEAD = frozenset({"STANDING START", "EXTRA FORMATION LAP"})
TIME_TO_GRID = timedelta(minutes=3)

RECENT_LAPS = 3
"""Laps in the recent-pace median."""

TRACK_STATUS_SEVERITY = {
    TrackStatus.GREEN: 0,
    TrackStatus.YELLOW: 1,
    TrackStatus.VSC_ENDING: 2,
    TrackStatus.VSC: 3,
    TrackStatus.SAFETY_CAR: 4,
    TrackStatus.RED: 5,
}


class PitSource(StrEnum):
    """Where a session's in-lap labels and stop counts come from."""

    RECORDED = "recorded"
    INFERRED = "inferred"


class Role(StrEnum):
    """What a column may be used for."""

    KEY = "key"
    META = "meta"
    FEATURE = "feature"
    TARGET = "target"
    LABEL = "label"


@dataclass(frozen=True)
class Column:
    """One column of the feature set.

    Attributes:
        name: Column name.
        role: Its role.
        dtype: Polars dtype name (``Int64``, ``Float64``, ``String``, ``Boolean``,
            ``Datetime``, ``List(String)``).
        description: Meaning, source and when it is known.
    """

    name: str
    role: Role
    dtype: str
    description: str


def _c(name: str, role: Role, dtype: str, description: str) -> Column:
    return Column(name, role, dtype, description)


K, M, F, T, L = Role.KEY, Role.META, Role.FEATURE, Role.TARGET, Role.LABEL
COLUMNS: tuple[Column, ...] = (
    _c("session_id", K, "String", "Session"),
    _c("driver_id", K, "String", "Driver"),
    _c("lap", K, "Int64", "Lap n the row describes (n >= 2)"),
    _c("season", M, "Int64", "Season"),
    _c("circuit_id", M, "String", "Circuit (reference data, known before the session)"),
    _c("session_type", M, "String", "R or S"),
    _c("team_id", M, "String", "Team on the session entry list (known before the session)"),
    _c("cutoff_utc", M, "Datetime", "When lap n-1's completion became available"),
    _c("features_as_of_utc", M, "Datetime", "Latest time any feature value became known"),
    _c("unknown", M, "List(String)", "column:reason for every null key, meta or feature value"),
    _c(
        "pit_source",
        M,
        "String",
        "recorded: from pit records; inferred: the session has none, from out-lap flags",
    ),
    _c("laps_completed", F, "Int64", "Laps the car had completed (normally n-1)"),
    _c("leader_laps", F, "Int64", "Laps completed by the leader"),
    _c("order_at_line", F, "Int64", "Running order at the car's last line crossing (derived)"),
    _c("laps_down_at_line", F, "Int64", "Laps behind the leader at that crossing"),
    _c("gap_to_leader_at_line_ms", F, "Int64", "Behind the leader's crossing of the same lap"),
    _c("interval_to_ahead_at_line_ms", F, "Int64", "Behind the car ahead on the same lap"),
    _c("compound", F, "String", "Tyre compound role fitted (soft/medium/hard/...)"),
    _c("stint_number", F, "Int64", "Stint number"),
    _c(
        "compounds_used",
        F,
        "List(String)",
        "Compounds a lap was completed on so far, lap 1 included (wet tyres lift the rule)",
    ),
    _c(
        "tyre_history_doubtful",
        F,
        "Boolean",
        "A stint on another compound began without a pit stop: the tyre history is unsure",
    ),
    _c("tyre_age_laps", F, "Int64", "Laps on the set at the cutoff (derived)"),
    _c("stint_laps", F, "Int64", "Laps completed in the current stint"),
    _c("pit_stops", F, "Int64", "Pit-lane visits completed (see pit_source)"),
    _c("last_lap_time_ms", F, "Int64", "Time of lap n-1"),
    _c("last_lap_green", F, "Boolean", "Lap n-1 ran entirely under green, as known at the cutoff"),
    _c(
        "recent_median_lap_ms",
        F,
        "Float64",
        "Median of the stint's last 3 green laps, out-lap excluded",
    ),
    _c("recent_laps", F, "Int64", "Laps in that median (0-3)"),
    _c("track_status", F, "String", "Track status at the cutoff (derived from race control)"),
    _c("air_temp_c", F, "Float64", "Latest air temperature"),
    _c("track_temp_c", F, "Float64", "Latest track temperature"),
    _c("humidity_pct", F, "Float64", "Latest relative humidity"),
    _c("rainfall", F, "Boolean", "Latest rainfall flag"),
    _c("wind_speed_mps", F, "Float64", "Latest wind speed"),
    _c("weather_age_s", F, "Float64", "Seconds since the latest weather sample became known"),
    _c("target_lap_time_ms", T, "Int64", "Time of lap n"),
    _c("target_sector_1_ms", T, "Int64", "Sector 1 of lap n"),
    _c("target_sector_2_ms", T, "Int64", "Sector 2 of lap n"),
    _c("target_sector_3_ms", T, "Int64", "Sector 3 of lap n"),
    _c("label_lap_end_utc", L, "Datetime", "When lap n was completed"),
    _c("label_is_pit_out_lap", L, "Boolean", "Lap n started in the pit lane (source flag)"),
    _c(
        "label_is_pit_in_lap",
        L,
        "Boolean",
        "A pit stop is recorded on lap n, or lap n+1 is an out-lap (see pit_source)",
    ),
    _c("label_compound", L, "String", "Compound at the end of lap n"),
    _c("label_stint_number", L, "Int64", "Stint at the end of lap n"),
    _c("label_tyre_age_laps", L, "Int64", "Laps on the set at the end of lap n"),
    _c("label_unknown", L, "List(String)", "column:reason for every null target or label"),
    _c(
        "label_track_status_worst",
        L,
        "String",
        "Most severe track status during lap n (its own start to end)",
    ),
)
COLUMN_NAMES = tuple(c.name for c in COLUMNS)


def columns_with(role: Role) -> tuple[str, ...]:
    """Names of the columns with ``role``."""
    return tuple(c.name for c in COLUMNS if c.role is role)


class LeakageError(RuntimeError):
    """A feature used a value that became known after the row's cutoff."""


@dataclass(frozen=True)
class SessionContext:
    """Static facts about a session, known before it starts.

    Attributes:
        session_id: Session.
        season: Season.
        circuit_id: Circuit.
        session_type: Session type code.
        teams: Team of each entered driver.
    """

    session_id: str
    season: int
    circuit_id: str
    session_type: str
    teams: dict[str, str] = field(default_factory=dict)


# ----------------------------------------------------------------- features


class _Collector:
    """Collects values for one row, checking each one's availability."""

    def __init__(self, cutoff: datetime, row: dict[str, Any]) -> None:
        self.cutoff = cutoff
        self.row = row
        self.latest: datetime | None = None
        self.unknown: list[str] = []

    def known(self, at: datetime, what: str) -> None:
        if at > self.cutoff:
            raise LeakageError(f"{what} became known at {at}, after the cutoff {self.cutoff}")
        self.latest = at if self.latest is None or at > self.latest else self.latest

    def value(self, name: str, field_value: Any) -> Any:
        """Store a race-state field value (observed, derived or unknown)."""
        if isinstance(field_value, Observed | Derived):
            self.known(field_value.as_of_utc, name)
            value = field_value.value
            self.row[name] = value.value if isinstance(value, StrEnum) else value
            return value
        assert isinstance(field_value, Unknown)
        self.row[name] = None
        self.unknown.append(f"{name}:{field_value.reason.value}")
        return None

    def plain(self, name: str, value: Any, reason: str) -> None:
        """Store a value computed from counts and line times."""
        self.row[name] = value
        if value is None:
            self.unknown.append(f"{name}:{reason}")


def _status_timeline(state: RaceState) -> list[tuple[datetime, TrackStatus]]:
    """Track-status changes from the race-control messages in the state.

    Uses the reducer's own rule on messages already applied, so it is known at the
    state's cutoff. Before the first status-setting message the status is unknown.
    """
    timeline: list[tuple[datetime, TrackStatus]] = []
    current: TrackStatus | None = None
    pending = False
    for entry in state.race_control:
        new = track_status_after(
            current,
            category=entry.category,
            flag=entry.flag,
            scope=entry.scope,
            message=entry.message,
            safety_car_start_pending=pending,
        )
        pending = safety_car_start_pending([(entry.category, entry.message)], pending)
        if new is not None and new is not current:
            timeline.append((entry.time_utc, new))
            current = new
    return hold_until_restart(timeline, state.race_control)


def hold_until_restart(
    timeline: list[tuple[datetime, TrackStatus]], messages: Iterable[RaceControlEntry]
) -> list[tuple[datetime, TrackStatus]]:
    """Keep the safety car in force until the cars really start again.

    Race control sends ``STANDING START`` while the field still follows the safety car
    to the grid: the start comes 2 to 2.5 minutes later (2024 Monaco, 2026 Monaco, Monza
    and others). Those laps, with the stop on the grid, are up to 110 s slower and no
    racing laps. ``EXTRA FORMATION LAP`` adds one more. Before the race has started the
    messages announce the normal start and change nothing.
    """
    holds = []
    started = False
    for entry in messages:
        text = entry.message.strip().upper()
        if entry.category == "SessionStatus" and text.startswith("SESSION STARTED"):
            started = True
        elif started and text in GRID_AHEAD:
            holds.append((entry.time_utc, entry.time_utc + TIME_TO_GRID))
    if not holds:
        return timeline
    changes = sorted({t for t, _ in timeline} | {t for hold in holds for t in hold})
    out: list[tuple[datetime, TrackStatus]] = []
    for moment in changes:
        before = [status for time, status in timeline if time <= moment]
        if not before:
            continue
        status = before[-1]
        if status is TrackStatus.GREEN and any(a <= moment < b for a, b in holds):
            status = TrackStatus.SAFETY_CAR
        if not out or out[-1][1] is not status:
            out.append((moment, status))
    return out


def _green_between(
    timeline: list[tuple[datetime, TrackStatus]], start: datetime, end: datetime
) -> bool:
    """Whether the status was green (and known) for the whole of ``[start, end]``."""
    before = [status for time, status in timeline if time <= start]
    during = [status for time, status in timeline if start < time <= end]
    if not before or before[-1] is not TrackStatus.GREEN:
        return False
    return all(status is TrackStatus.GREEN for status in during)


def _green_stint_lap_times(
    car: CarState, timeline: list[tuple[datetime, TrackStatus]]
) -> list[int]:
    """Lap times of the stint's green laps from consecutive crossings, out-lap excluded."""
    if car.stint_start_lap is None:
        return []
    times = []
    for lap in range(car.stint_start_lap + 1, car.laps_completed + 1):
        end, start = car.line_times.get(lap), car.line_times.get(lap - 1)
        if end is not None and start is not None and _green_between(timeline, start, end):
            times.append(round((end - start).total_seconds() * 1000))
    return times


def pit_source_of(events: Iterable[EventEnvelope]) -> PitSource:
    """Whether the session has any pit record (a fact about its data, not the race)."""
    pit_events = (EventType.PIT_ENTRY, EventType.PIT_EXIT)
    recorded = any(event.event_type in pit_events for event in events)
    return PitSource.RECORDED if recorded else PitSource.INFERRED


def _note_out_lap(flags: dict[str, dict[int, bool | None]], event: EventEnvelope) -> None:
    """Remember a completed lap's out-lap flag (first event of a lap wins)."""
    if event.event_type is not EventType.LAP_COMPLETED:
        return
    if event.driver_id is None or event.lap is None:
        return
    payload = event.payload
    assert isinstance(payload, p.LapCompleted)
    flags.setdefault(event.driver_id, {}).setdefault(event.lap, payload.is_pit_out_lap)


def _inferred_stops(
    out_laps: Mapping[int, bool | None], laps_completed: int
) -> tuple[int | None, str]:
    """Stops completed, counted from out-lap flags, and why they are unknown if so.

    Lap 1 is not a stop: a flag there is a pit-lane start. A later lap that was not
    seen, or has no flag, could have been an out-lap.
    """
    laps = range(2, laps_completed + 1)
    if any(lap not in out_laps for lap in laps):
        return None, "lap_not_seen"
    flags = [out_laps[lap] for lap in laps]
    if None in flags:
        return None, "out_lap_flag_unknown"
    return sum(flag is True for flag in flags), ""


def features_at(
    state: RaceState,
    driver_id: str,
    lap: int,
    cutoff: datetime,
    context: SessionContext,
    out_laps: Mapping[int, bool | None] | None = None,
) -> dict[str, Any]:
    """Return the key, meta and feature columns of one row from the state at its cutoff.

    Args:
        state: Race state built from exactly the events available at ``cutoff``.
        driver_id: Driver.
        lap: The lap the row describes.
        cutoff: The row's cutoff.
        context: Static session facts.
        out_laps: Only for a session without pit records: the out-lap flag of each lap
            the driver completed by ``cutoff``, from which stops are counted.

    Returns:
        Column values (targets and labels are added separately).

    Raises:
        LeakageError: If any value used became known after ``cutoff``.
    """
    row: dict[str, Any] = {
        "session_id": context.session_id,
        "driver_id": driver_id,
        "lap": lap,
        "season": context.season,
        "circuit_id": context.circuit_id,
        "session_type": context.session_type,
        "team_id": context.teams.get(driver_id),
        "cutoff_utc": cutoff,
        "pit_source": (PitSource.RECORDED if out_laps is None else PitSource.INFERRED).value,
    }
    out = _Collector(cutoff, row)
    if row["team_id"] is None:
        out.unknown.append("team_id:not_on_entry_list")
    car = state.cars[driver_id]
    for crossing in car.line_times.values():
        out.known(crossing, "line crossing")
    out.plain("laps_completed", car.laps_completed, "")
    out.plain("leader_laps", state.leader_laps, "")
    out.value("order_at_line", car.order_at_line)
    out.value("laps_down_at_line", car.laps_down_at_line)
    out.value("gap_to_leader_at_line_ms", car.gap_to_leader_at_line_ms)
    out.value("interval_to_ahead_at_line_ms", car.interval_to_ahead_at_line_ms)
    out.value("compound", car.compound)
    out.value("stint_number", car.stint_number)
    out.plain("compounds_used", [c.value for c in car.compounds_used], "")
    # Without pit records every stop looks like a change of compound without one.
    doubtful = car.tyre_history_doubtful if out_laps is None else None
    out.plain("tyre_history_doubtful", doubtful, "no_pit_records")
    out.value("tyre_age_laps", car.tyre_age_laps)
    stint_laps = (
        car.laps_completed - car.stint_start_lap + 1 if car.stint_start_lap is not None else None
    )
    out.plain("stint_laps", stint_laps, "no_stint_seen")
    if out_laps is None:
        out.plain("pit_stops", car.pit_stops, "")
    else:
        out.plain("pit_stops", *_inferred_stops(out_laps, car.laps_completed))
    out.value("last_lap_time_ms", car.last_lap_time_ms)
    for entry in state.race_control:
        if entry.time_utc > cutoff:
            out.known(entry.time_utc, "race-control message")
    # A restart still ahead (see hold_until_restart) has not happened at the cutoff.
    timeline = [(time, status) for time, status in _status_timeline(state) if time <= cutoff]
    for time, _ in timeline:
        out.known(time, "race-control message")
    previous = car.line_times.get(car.laps_completed - 1)
    last = car.line_times.get(car.laps_completed)
    out.plain(
        "last_lap_green",
        _green_between(timeline, previous, last) if previous and last else None,
        "no_previous_crossing",
    )
    recent = _green_stint_lap_times(car, timeline)[-RECENT_LAPS:]
    out.plain(
        "recent_median_lap_ms",
        float(statistics.median(recent)) if recent else None,
        "no_green_stint_lap",
    )
    out.plain("recent_laps", len(recent), "")
    out.value("track_status", state.track_status)
    weather = state.weather
    out.value("air_temp_c", weather.air_temp_c)
    out.value("track_temp_c", weather.track_temp_c)
    out.value("humidity_pct", weather.humidity_pct)
    out.value("rainfall", weather.rainfall)
    out.value("wind_speed_mps", weather.wind_speed_mps)
    sample = weather.air_temp_c
    out.plain(
        "weather_age_s",
        (cutoff - sample.as_of_utc).total_seconds()
        if isinstance(sample, Observed | Derived)
        else None,
        "no_weather_yet",
    )
    row["features_as_of_utc"] = out.latest
    row["unknown"] = sorted(out.unknown)
    return row


# ----------------------------------------------------------------- targets, labels


def _targets(event: EventEnvelope | None) -> tuple[dict[str, Any], list[str]]:
    names = {
        "target_lap_time_ms": "lap_time_ms",
        "target_sector_1_ms": "sector_1_ms",
        "target_sector_2_ms": "sector_2_ms",
        "target_sector_3_ms": "sector_3_ms",
    }
    if event is None:
        return dict.fromkeys(names), [f"{n}:no_lap_event" for n in names]
    payload = event.payload
    assert isinstance(payload, p.LapCompleted)
    values: dict[str, Any] = {}
    unknown = []
    for column, attribute in names.items():
        values[column] = getattr(payload, attribute)
        if values[column] is None:
            reason = payload.unknown_reasons.get(attribute, "missing")
            unknown.append(f"{column}:{reason}")
    return values, unknown


def _labels_at_lap_end(state: RaceState, driver_id: str) -> dict[str, Any]:
    """Tyre labels from the state right after the car completed the lap."""
    car = state.cars[driver_id]

    def plain(value: Any) -> Any:
        if isinstance(value, Observed | Derived):
            inner = value.value
            return inner.value if isinstance(inner, StrEnum) else inner
        return None

    return {
        "label_compound": plain(car.compound),
        "label_stint_number": plain(car.stint_number),
        "label_tyre_age_laps": plain(car.tyre_age_laps),
    }


def _track_status_timeline(
    history: Sequence[EventEnvelope], start: RaceState
) -> list[tuple[datetime, str]]:
    """Track status after each change, by event time, over the whole session."""
    timeline: list[tuple[datetime, str]] = []
    state = start
    for event in history:
        state, _ = apply(state, event)
        status = state.track_status
        if isinstance(status, Observed | Derived):
            value = status.value.value
            if not timeline or timeline[-1][1] != value:
                timeline.append((event.event_time_utc, value))
    held = hold_until_restart([(t, TrackStatus(v)) for t, v in timeline], state.race_control)
    return [(time, status.value) for time, status in held]


def _worst_status(
    timeline: list[tuple[datetime, str]], start: datetime, end: datetime
) -> str | None:
    """Most severe status in force at any moment of ``[start, end]``."""
    in_force = [status for time, status in timeline if time <= start][-1:]
    during = [status for time, status in timeline if start < time <= end]
    seen = in_force + during
    if not seen:
        return None
    return max(seen, key=lambda s: TRACK_STATUS_SEVERITY[TrackStatus(s)])


# ----------------------------------------------------------------- building rows


@dataclass
class SessionRows:
    """Rows of one session and the laps that produced none.

    Attributes:
        rows: One dict per row, columns as in :data:`COLUMN_NAMES`.
        findings: Counts of laps without a row, by reason.
    """

    rows: list[dict[str, Any]]
    findings: dict[str, int]


def availability_order(events: Iterable[EventEnvelope]) -> list[EventEnvelope]:
    """Events in the order they became available."""
    return sorted(events, key=lambda e: (e.available_at_utc, order_key(e)))


def _new_engine(context: SessionContext, entry_list: Iterable[str]) -> RaceStateEngine:
    return RaceStateEngine(initial_state(context.session_id, entry_list), EngineConfig())


class LapRowBuilder:
    """Rows of one session, built as its race state advances.

    After every event available at a moment has been applied, :meth:`update` records the
    features of each car that just completed a lap. :meth:`rows_known` then gives the table
    as it can be known at that moment, for replay and live mode; :meth:`finished` gives the
    table of a whole session, for training.

    Args:
        context: Static session facts.
        pit_source: Whether the session's source has pit records.
    """

    def __init__(self, context: SessionContext, pit_source: PitSource) -> None:
        """Start before any event."""
        self.context = context
        self.inferred = pit_source is PitSource.INFERRED
        self._features: dict[tuple[str, int], dict[str, Any]] = {}
        self._lap_end: dict[tuple[str, int], tuple[datetime, dict[str, Any]]] = {}
        self._lap_events: dict[tuple[str, int], EventEnvelope] = {}
        self._pit_laps: set[tuple[str, int]] = set()
        self._out_laps: dict[str, dict[int, bool | None]] = {}

    def fork(self) -> LapRowBuilder:
        """An independent builder with the same rows (finished rows are never changed)."""
        copy = LapRowBuilder.__new__(LapRowBuilder)
        copy.context, copy.inferred = self.context, self.inferred
        copy._features = dict(self._features)
        copy._lap_end = dict(self._lap_end)
        copy._lap_events = dict(self._lap_events)
        copy._pit_laps = set(self._pit_laps)
        copy._out_laps = {driver: dict(laps) for driver, laps in self._out_laps.items()}
        return copy

    def update(self, state: RaceState, batch: Iterable[EventEnvelope], moment: datetime) -> None:
        """Record what the events of ``batch``, just applied to ``state``, completed."""
        events = list(batch)
        for event in events:
            _note_out_lap(self._out_laps, event)
        for event in events:
            if event.driver_id is None or event.lap is None:
                continue
            key = (event.driver_id, event.lap)
            if event.event_type in (EventType.PIT_ENTRY, EventType.PIT_EXIT):
                self._pit_laps.add(key)
            if event.event_type is not EventType.LAP_COMPLETED or key in self._lap_events:
                continue
            self._lap_events[key] = event
            self._lap_end[key] = (
                event.event_time_utc,
                _labels_at_lap_end(state, event.driver_id),
            )
            self._features[(event.driver_id, event.lap + 1)] = features_at(
                state,
                event.driver_id,
                event.lap + 1,
                moment,
                self.context,
                self._out_laps[event.driver_id] if self.inferred else None,
            )

    def _row(self, key: tuple[str, int], timeline: list[tuple[datetime, str]]) -> dict[str, Any]:
        pit_lap: tuple[bool | None, str] = (key in self._pit_laps, "")
        if self.inferred:
            pit_lap = _inferred_in_lap(self._out_laps[key[0]], key[1])
        row = _complete(
            self._features[key], self._lap_events[key], self._lap_end[key], pit_lap, timeline
        )
        # A stop without a pit record: a green lap followed by an out-lap. (After a red
        # flag an out-lap follows without a stop.)
        followed_by_out_lap = self._out_laps[key[0]].get(key[1] + 1) is True
        if followed_by_out_lap and row["label_track_status_worst"] == "green":
            row["label_is_pit_in_lap"] = True
        return row

    def rows_known(self, state: RaceState) -> list[dict[str, Any]]:
        """Every row as known now.

        A lap still being driven has its features but no targets or labels, except that an
        entry to the pits on it may already be known.
        """
        timeline = [(time, status.value) for time, status in _status_timeline(state)]
        rows = []
        for key in sorted(self._features):
            if key in self._lap_events:
                rows.append(self._row(key, timeline))
                continue
            row = {**dict.fromkeys(COLUMN_NAMES), **self._features[key]}
            later = [*columns_with(Role.TARGET), *columns_with(Role.LABEL)]
            if key in self._pit_laps:
                row["label_is_pit_in_lap"] = True
                later.remove("label_is_pit_in_lap")
            later.remove("label_unknown")
            row["label_unknown"] = sorted(f"{name}:lap_not_completed" for name in later)
            rows.append(row)
        return rows

    def finished(self, history: Sequence[EventEnvelope], start: RaceState) -> SessionRows:
        """Rows of the laps completed, with labels from the whole history."""
        timeline = _track_status_timeline(history, start)
        # A driver who started no further timed lap (finished, retired, or the lap could
        # not be placed in time) leaves a row without a lap: nothing to learn from.
        rows = [
            self._row(key, timeline) for key in sorted(self._features) if key in self._lap_events
        ]
        missing = len(self._features) - len(rows)
        return SessionRows(rows=rows, findings={"no_target_lap": missing} if missing else {})


def lap_rows(
    events: Sequence[EventEnvelope], entry_list: Iterable[str], context: SessionContext
) -> SessionRows:
    """Build every row of a session in one pass.

    Events are fed in order of availability. After all events available at a given
    moment are applied, each lap completion among them yields the features of the
    driver's next lap (cutoff = that moment) and the end-of-lap labels of the lap
    just completed.

    Args:
        events: The session's events (any order).
        entry_list: Entered drivers.
        context: Static session facts.

    Returns:
        Rows sorted by driver and lap, and findings.
    """
    entries = list(entry_list)
    engine = _new_engine(context, entries)
    builder = LapRowBuilder(context, pit_source_of(events))
    for moment, group in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        batch = list(group)
        for event in batch:
            engine.ingest(event)
        engine.flush()
        builder.update(engine.state, batch, moment)
    return builder.finished(engine.history, initial_state(context.session_id, entries))


def _inferred_in_lap(out_laps: Mapping[int, bool | None], lap: int) -> tuple[bool | None, str]:
    """Whether the car pitted on ``lap``: its next lap is an out-lap.

    A car's last lap has no next one, so whether it ended in the pits is unknown.
    """
    if lap + 1 not in out_laps:
        return None, "no_following_lap"
    return out_laps[lap + 1], "out_lap_flag_unknown"


def _lap_start(row: dict[str, Any], payload: p.LapCompleted, end: datetime) -> datetime:
    """Start of the lap for labels: its end minus its time, else the row cutoff.

    Usually equal to the cutoff. Around red flags OpenF1 can date a lap's start
    before the previous lap's end (2024 Japanese GP, lap 2), and the lap's own
    window is the one that contains the stoppage.
    """
    cutoff: datetime = row["cutoff_utc"]
    if payload.lap_time_ms is not None:
        return min(end - timedelta(milliseconds=payload.lap_time_ms), cutoff)
    return min(cutoff, end)


def _complete(
    row: dict[str, Any],
    event: EventEnvelope,
    end: tuple[datetime, dict[str, Any]],
    pit_lap: tuple[bool | None, str],
    timeline: list[tuple[datetime, str]],
) -> dict[str, Any]:
    targets, unknown = _targets(event)
    payload = event.payload
    assert isinstance(payload, p.LapCompleted)
    end_time, tyre = end
    labels = {
        "label_lap_end_utc": end_time,
        "label_is_pit_out_lap": payload.is_pit_out_lap,
        "label_is_pit_in_lap": pit_lap[0],
        **tyre,
        "label_track_status_worst": _worst_status(
            timeline, _lap_start(row, payload, end_time), end_time
        ),
    }
    for name, value in labels.items():
        if value is None:
            reason = pit_lap[1] if name == "label_is_pit_in_lap" else "unknown"
            unknown.append(f"{name}:{reason}")
    complete = {**row, **targets, **labels}
    complete["unknown"] = sorted(row["unknown"])
    complete["label_unknown"] = sorted(unknown)
    return {name: complete[name] for name in COLUMN_NAMES}


def features_as_of(
    events: Sequence[EventEnvelope],
    entry_list: Iterable[str],
    context: SessionContext,
    driver_id: str,
    lap: int,
    cutoff: datetime,
) -> dict[str, Any]:
    """The definition of a row's features: replay only what was available at ``cutoff``.

    Builds a fresh engine from the events with ``available_at_utc <= cutoff`` and
    extracts the features. :func:`lap_rows` must give identical key, meta and
    feature values; the leakage tests check that.

    Args:
        events: The session's events (any order; later ones are ignored, except that
            they decide whether the session has pit records).
        entry_list: Entered drivers.
        context: Static session facts.
        driver_id: Driver.
        lap: Lap the row describes.
        cutoff: Row cutoff.

    Returns:
        Key, meta and feature columns.
    """
    engine = _new_engine(context, entry_list)
    out_laps: dict[str, dict[int, bool | None]] = {}
    for event in availability_order(events):
        if event.available_at_utc > cutoff:
            break
        engine.ingest(event)
        _note_out_lap(out_laps, event)
    engine.flush()
    inferred = pit_source_of(events) is PitSource.INFERRED
    flags = out_laps.get(driver_id, {}) if inferred else None
    return features_at(engine.state, driver_id, lap, cutoff, context, flags)


__all__ = [
    "COLUMNS",
    "COLUMN_NAMES",
    "FEATURE_SET",
    "RECENT_LAPS",
    "VERSION",
    "Column",
    "LapRowBuilder",
    "LeakageError",
    "PitSource",
    "Role",
    "SessionContext",
    "SessionRows",
    "availability_order",
    "columns_with",
    "features_as_of",
    "features_at",
    "lap_rows",
    "pit_source_of",
]
