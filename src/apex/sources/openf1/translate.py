"""Translate OpenF1 records into APEX timing models.

Driver identity is resolved by the caller (it needs reference data); these
functions take the resolved ``driver_id``. Values OpenF1 does not report stay
``None``; values that cannot be interpreted are reported as quality issues with the
original value and stored as unknown.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from apex.domain.enums import NominalCompound, SessionType
from apex.domain.quality import QualityIssue, Severity
from apex.domain.timing import (
    GridPosition,
    Lap,
    PitStop,
    RaceControlMessage,
    SessionResult,
    Stint,
    WeatherSample,
)
from apex.sources.openf1.schemas import (
    Gap,
    OLap,
    OPit,
    ORaceControl,
    OSessionResult,
    OStartingGrid,
    OStint,
    OWeather,
)

SESSION_NAMES: dict[str, SessionType] = {
    "Practice 1": SessionType.FP1,
    "Practice 2": SessionType.FP2,
    "Practice 3": SessionType.FP3,
    "Qualifying": SessionType.Q,
    "Sprint Shootout": SessionType.SQ,
    "Sprint Qualifying": SessionType.SQ,
    "Sprint": SessionType.S,
    "Race": SessionType.R,
}
"""OpenF1 ``session_name`` → session type. Other names (e.g. testing days
"Day 1") are not championship sessions."""

_LAPS = re.compile(r"^\+(\d+) LAPS?$")
_COMPOUNDS = {c.value.upper(): c for c in NominalCompound}


@dataclass
class Translated[T]:
    """A translated value plus any issues found."""

    value: T
    issues: list[QualityIssue] = field(default_factory=list)


def session_type_for(name: str) -> SessionType | None:
    """Return the session type for an OpenF1 session name, if it is one."""
    return SESSION_NAMES.get(name)


def _issue(entity: str, key: dict[str, object], rule: str, detail: str) -> QualityIssue:
    return QualityIssue(
        entity_type=entity, entity_key=key, rule=rule, severity=Severity.WARNING, detail=detail
    )


def parse_gap(value: Gap) -> tuple[float | None, int | None, bool]:
    """Parse a gap: seconds, ``"+N LAP(S)"`` or ``None``.

    Returns:
        ``(seconds, laps_behind, understood)``.
    """
    if value is None:
        return None, None, True
    if isinstance(value, float | int):
        return float(value), None, True
    match = _LAPS.fullmatch(value.strip())
    if match:
        return None, int(match.group(1)), True
    return None, None, False


def to_result(
    record: OSessionResult, session_id: str, driver_id: str
) -> Translated[SessionResult]:
    """Translate a classification row (race-like or qualifying)."""
    key = {"session_id": session_id, "car_number": record.driver_number}
    issues: list[QualityIssue] = []
    raw_gap = None if record.gap_to_leader is None else json.dumps(record.gap_to_leader)
    duration_s = gap_s = None
    laps_behind = None
    q: list[float | None] = [None, None, None]
    if isinstance(record.duration, list):
        if len(record.duration) != 3:
            issues.append(
                _issue(
                    "session_result",
                    key,
                    "unexpected_phase_count",
                    f"expected 3 qualifying durations, got {record.duration!r}",
                )
            )
        q = [*record.duration[:3], *[None] * (3 - min(3, len(record.duration)))]
    else:
        duration_s = record.duration
    if not isinstance(record.gap_to_leader, list):
        gap_s, laps_behind, understood = parse_gap(record.gap_to_leader)
        if not understood:
            issues.append(
                _issue(
                    "session_result",
                    key,
                    "unparsable_gap",
                    f"gap {record.gap_to_leader!r} not understood; kept only as raw text",
                )
            )
    result = SessionResult(
        session_id=session_id,
        driver_id=driver_id,
        car_number=record.driver_number,
        position=record.position,
        points=record.points,
        number_of_laps=record.number_of_laps,
        dnf=record.dnf,
        dns=record.dns,
        dsq=record.dsq,
        duration_s=duration_s,
        q1_s=q[0],
        q2_s=q[1],
        q3_s=q[2],
        gap_to_leader_s=gap_s,
        laps_behind=laps_behind,
        gap_to_leader_raw=raw_gap,
    )
    return Translated(result, issues)


def to_grid(record: OStartingGrid, session_id: str, driver_id: str) -> GridPosition:
    """Translate a starting-grid row."""
    return GridPosition(
        session_id=session_id,
        driver_id=driver_id,
        car_number=record.driver_number,
        position=record.position,
        qualifying_lap_s=record.lap_duration,
    )


def to_lap(record: OLap, session_id: str, driver_id: str) -> Lap:
    """Translate a lap."""
    return Lap(
        session_id=session_id,
        driver_id=driver_id,
        lap_number=record.lap_number,
        start_utc=record.date_start,
        lap_time_s=record.lap_duration,
        sector1_s=record.duration_sector_1,
        sector2_s=record.duration_sector_2,
        sector3_s=record.duration_sector_3,
        speed_i1_kph=record.i1_speed,
        speed_i2_kph=record.i2_speed,
        speed_trap_kph=record.st_speed,
        is_pit_out_lap=record.is_pit_out_lap,
    )


def to_stint(record: OStint, session_id: str, driver_id: str) -> Translated[Stint]:
    """Translate a stint; an unrecognised compound is kept raw and reported."""
    compound = _COMPOUNDS.get(record.compound.upper()) if record.compound else None
    issues = []
    if record.compound and compound is None:
        issues.append(
            QualityIssue(
                entity_type="stint",
                entity_key={
                    "session_id": session_id,
                    "driver_id": driver_id,
                    "stint_number": record.stint_number,
                },
                rule="unknown_compound",
                severity=Severity.INFO,
                detail=f"compound {record.compound!r} is not a nominal compound; kept raw",
            )
        )
    stint = Stint(
        session_id=session_id,
        driver_id=driver_id,
        stint_number=record.stint_number,
        compound_raw=record.compound,
        compound=compound,
        lap_start=record.lap_start,
        lap_end=record.lap_end,
        tyre_age_at_start=record.tyre_age_at_start,
    )
    if stint.is_empty:
        issues.append(
            QualityIssue(
                entity_type="stint",
                entity_key={
                    "session_id": session_id,
                    "driver_id": driver_id,
                    "stint_number": record.stint_number,
                },
                rule="empty_stint",
                severity=Severity.INFO,
                detail=(
                    f"laps {record.lap_start}-{record.lap_end}: no completed lap; stored as given"
                ),
            )
        )
    return Translated(stint, issues)


def to_pit(record: OPit, session_id: str, driver_id: str) -> PitStop:
    """Translate a pit-lane visit."""
    return PitStop(
        session_id=session_id,
        driver_id=driver_id,
        time_utc=record.date,
        lap_number=record.lap_number,
        lane_s=record.lane_duration,
        stationary_s=record.stop_duration,
    )


def to_weather(record: OWeather, session_id: str) -> WeatherSample:
    """Translate a weather reading."""
    return WeatherSample(
        session_id=session_id,
        time_utc=record.date,
        air_temp_c=record.air_temperature,
        track_temp_c=record.track_temperature,
        humidity_pct=record.humidity,
        pressure_mbar=record.pressure,
        rainfall=record.rainfall,
        wind_direction_deg=record.wind_direction,
        wind_speed_ms=record.wind_speed,
    )


def to_race_control(
    record: ORaceControl, session_id: str, driver_id: str | None
) -> RaceControlMessage:
    """Translate a race-control message (the car number is kept as published).

    Since 2026 OpenF1 gives messages from before the first lap the lap number 0; until
    then it gave none. Both are stored without a lap.
    """
    return RaceControlMessage(
        session_id=session_id,
        time_utc=record.date,
        category=record.category,
        flag=record.flag,
        scope=record.scope,
        sector=record.sector,
        driver_id=driver_id,
        car_number=record.driver_number,
        lap_number=None if record.lap_number == 0 else record.lap_number,
        qualifying_phase=record.qualifying_phase,
        message=record.message,
    )
