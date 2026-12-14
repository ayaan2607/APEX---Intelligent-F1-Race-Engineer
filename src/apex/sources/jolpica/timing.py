"""Translate Jolpica lap, pit-stop and result records into APEX timing models.

Values are stored as Jolpica gives them. Where a value needs interpretation (a
local time of day, a classification code), the original text is kept alongside
and the mapping is documented here:

* ``positionText`` → ``dnf`` / ``dns`` / ``dsq``: a number means classified (all
  three false); ``R`` retired (``dnf``); ``D`` disqualified and ``E`` excluded
  (``dsq``); ``W`` withdrawn (``dns``). ``N`` (not classified), ``F`` (failed to
  qualify) and anything else leave the flags unknown.
* ``position`` is stored only for classified rows (numeric ``positionText``); the
  order Jolpica gives retirements is kept in ``position_text``.
* Pit-stop times are local times of day without a date. They are placed on the
  race's local date (from the race start and the circuit's time zone); a time more
  than an hour before the start is taken to be after midnight.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from apex.domain.quality import QualityIssue, Severity
from apex.domain.timing import Lap, PitStop, SessionResult
from apex.sources.jolpica.schemas import JLapTiming, JPitStop, JQualifyingResult, JResult
from apex.sources.jolpica.translate import Translation

_DURATION = re.compile(r"^(?:(?:(\d+):)?(\d{1,2}):)?(\d{1,2}(?:\.\d+)?)$")
_TIME_OF_DAY = re.compile(r"^(\d{2}):(\d{2}):(\d{2})$")
_LAPS_BEHIND = re.compile(r"^\+(\d+) Laps?$")

LONG_PIT_STOP_S = 120.0
"""Pit-lane times above this are reported: usually a red-flag suspension."""

PIT_WINDOW_BEFORE = timedelta(hours=1)
PIT_WINDOW_AFTER = timedelta(hours=6)
"""A pit time must fall within this window around the race start (suspensions
can make a race long)."""

_FLAGS: dict[str, tuple[bool | None, bool | None, bool | None]] = {
    "R": (True, False, False),
    "D": (None, None, True),
    "E": (None, None, True),
    "W": (None, True, False),
}
"""``positionText`` code → (dnf, dns, dsq)."""

_UNFLAGGED_CODES = {"N", "F"}
DISQUALIFIED_STATUS = "Disqualified"


def parse_duration(text: str) -> float:
    """Parse ``SS.mmm``, ``M:SS.mmm`` or ``H:MM:SS.mmm`` into seconds.

    Raises:
        ValueError: If the text is in none of these forms.
    """
    match = _DURATION.fullmatch(text.strip())
    if match is None:
        raise ValueError(f"unrecognised duration {text!r}")
    hours, minutes, seconds = match.groups()
    decimals = len(seconds.partition(".")[2])
    total = int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds)
    return round(total, decimals)  # keep the text's precision, no float residue


def _optional_duration(text: str | None) -> float | None:
    return parse_duration(text) if text else None


def to_lap(session_id: str, driver_id: str, number: int, timing: JLapTiming) -> Lap:
    """Translate one lap timing.

    Raises:
        ValueError: If the lap time is not a duration, or the lap is invalid.
    """
    return Lap(
        session_id=session_id,
        driver_id=driver_id,
        lap_number=number,
        lap_time_s=_optional_duration(timing.time),
        position=timing.position,
    )


def pit_time_utc(text: str, race_start_utc: datetime, zone: ZoneInfo) -> tuple[datetime, bool]:
    """Convert a local pit time of day to UTC.

    Args:
        text: ``HH:MM:SS`` local time.
        race_start_utc: Race start (aware).
        zone: The circuit's time zone.

    Returns:
        ``(UTC time, crossed_midnight)``.

    Raises:
        ValueError: If the text is not ``HH:MM:SS`` or the time falls outside the
            race window.
    """
    match = _TIME_OF_DAY.fullmatch(text)
    if match is None:
        raise ValueError(f"unrecognised time of day {text!r}")
    hour, minute, second = (int(g) for g in match.groups())
    local_start = race_start_utc.astimezone(zone)
    local = datetime.combine(local_start.date(), time(hour, minute, second), tzinfo=zone)
    crossed = False
    if local < local_start - PIT_WINDOW_BEFORE:
        local += timedelta(days=1)
        crossed = True
    if local > local_start + PIT_WINDOW_AFTER:
        raise ValueError(
            f"local time {text} is outside the race window starting {local_start.isoformat()}"
        )
    return local.astimezone(race_start_utc.tzinfo), crossed


def to_pit_stop(
    session_id: str,
    driver_id: str,
    record: JPitStop,
    race_start_utc: datetime,
    zone: ZoneInfo,
) -> Translation[PitStop]:
    """Translate one pit stop, reporting long stops and stops after midnight.

    Raises:
        ValueError: If the time or duration cannot be interpreted.
    """
    time_utc, crossed = pit_time_utc(record.time, race_start_utc, zone)
    lane = _optional_duration(record.duration)
    stop = PitStop(
        session_id=session_id,
        driver_id=driver_id,
        time_utc=time_utc,
        lap_number=record.lap,
        lane_s=lane,
        stop_number=record.stop,
        time_local_raw=record.time,
    )
    key = {"session_id": session_id, "driver_id": driver_id, "stop_number": record.stop}
    issues = []
    if lane is not None and lane > LONG_PIT_STOP_S:
        issues.append(
            QualityIssue(
                entity_type="pit_stop",
                entity_key=key,
                rule="long_pit_stop",
                severity=Severity.INFO,
                detail=f"pit-lane time {record.duration} on lap {record.lap} (usually a "
                "red-flag suspension); stored as given",
            )
        )
    if crossed:
        issues.append(
            QualityIssue(
                entity_type="pit_stop",
                entity_key=key,
                rule="pit_time_after_midnight",
                severity=Severity.INFO,
                detail=f"local time {record.time} taken as the day after the race start",
            )
        )
    return Translation(stop, issues)


def classification_flags(position_text: str) -> tuple[bool | None, bool | None, bool | None]:
    """Return ``(dnf, dns, dsq)`` for a Jolpica ``positionText`` code."""
    if position_text.isdigit():
        return (False, False, False)
    return _FLAGS.get(position_text, (None, None, None))


def to_race_result(session_id: str, driver_id: str, row: JResult) -> Translation[SessionResult]:
    """Translate a race or sprint result row.

    Raises:
        ValueError: If a value is invalid.
    """
    classified = row.position_text.isdigit()
    dnf, dns, dsq = classification_flags(row.position_text)
    # Jolpica sometimes keeps a numeric positionText for a driver whose status
    # is "Disqualified" (e.g. 2024 Belgian GP). The status is unambiguous, so
    # the driver is disqualified and not classified; the conflict is reported.
    disqualified_by_status = classified and row.status == DISQUALIFIED_STATUS
    if disqualified_by_status:
        classified = False
        dnf, dns, dsq = _FLAGS["D"]
    time_text = row.time.time if row.time else None
    gap_s: float | None = None
    gap_raw: str | None = None
    laps_behind: int | None = None
    if time_text and time_text.startswith("+"):
        gap_s = parse_duration(time_text[1:])
        gap_raw = json.dumps(time_text)
    elif row.status and (match := _LAPS_BEHIND.fullmatch(row.status)):
        laps_behind = int(match.group(1))
        gap_raw = json.dumps(row.status)
    result = SessionResult(
        session_id=session_id,
        driver_id=driver_id,
        car_number=row.number,
        position=row.position if classified else None,
        points=row.points,
        number_of_laps=row.laps,
        dnf=dnf,
        dns=dns,
        dsq=dsq,
        duration_s=row.time.millis / 1000 if row.time and row.time.millis is not None else None,
        gap_to_leader_s=gap_s,
        laps_behind=laps_behind,
        gap_to_leader_raw=gap_raw,
        position_text=row.position_text,
        status_raw=row.status,
        grid=row.grid,
    )
    issues = []
    if disqualified_by_status:
        issues.append(
            QualityIssue(
                entity_type="session_result",
                entity_key={"session_id": session_id, "driver_id": driver_id},
                rule="position_text_status_conflict",
                severity=Severity.WARNING,
                detail=(
                    f"positionText {row.position_text!r} with status {row.status!r}; "
                    "stored as disqualified with no position"
                ),
            )
        )
    elif (
        not classified
        and row.position_text not in _FLAGS
        and (row.position_text not in _UNFLAGGED_CODES)
    ):
        issues.append(
            QualityIssue(
                entity_type="session_result",
                entity_key={"session_id": session_id, "driver_id": driver_id},
                rule="unknown_position_text",
                severity=Severity.WARNING,
                detail=f"positionText {row.position_text!r} is not a known code; flags unknown",
            )
        )
    return Translation(result, issues)


def to_qualifying_result(session_id: str, driver_id: str, row: JQualifyingResult) -> SessionResult:
    """Translate a qualifying result row.

    Raises:
        ValueError: If a phase time is not a duration.
    """
    return SessionResult(
        session_id=session_id,
        driver_id=driver_id,
        car_number=row.number,
        position=row.position,
        q1_s=_optional_duration(row.q1),
        q2_s=_optional_duration(row.q2),
        q3_s=_optional_duration(row.q3),
    )
