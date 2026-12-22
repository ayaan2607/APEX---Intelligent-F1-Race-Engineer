"""Race state: what is known about a session at one point in its event sequence.

Every field says how it is known (see :mod:`apex.domain.values`):

* **Observed** values come straight from an event's payload.
* **Derived** values are computed by a named, versioned rule in
  :mod:`apex.racestate.derive` (track status from race control, running order and
  gaps at the timing line, tyre age).
* **Unknown** values carry a reason. Nothing is filled in.

Predictions never live here; they are keyed to a state by its ``seq`` elsewhere.
Plain fields (``laps_completed``, ``line_times``, ``pit_stops``, ...) are counts and
times taken directly from the events applied so far.

The state is immutable. :func:`state_hash` gives a SHA-256 of its canonical JSON,
so two runs that apply the same events in the same order produce the same hashes.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime

from pydantic import Field

from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import (
    NominalCompound,
    PenaltyType,
    SessionPhase,
    TrackStatus,
    UnknownReason,
)
from apex.domain.identifiers import DriverId, SessionId
from apex.domain.values import FieldValue, Unknown

STATE_SCHEMA_VERSION = 2
"""2 (Milestone 28): :attr:`CarState.compounds_used` and :attr:`CarState.tyre_history_doubtful`."""
"""Version of the race-state shape. Part of every state hash."""

NOT_YET = Unknown(reason=UnknownReason.NOT_YET_AVAILABLE)
"""Initial value of fields no event has set yet."""


class PenaltyRecord(DomainModel):
    """A penalty issued to a driver, and whether it has been served."""

    penalty_type: PenaltyType
    seconds: int | None
    issued_utc: UtcDatetime
    served_utc: UtcDatetime | None = None


class RaceControlEntry(DomainModel):
    """A race-control message as applied to the state."""

    time_utc: UtcDatetime
    lap: int | None
    category: str
    flag: str | None
    scope: str | None
    sector: int | None
    message: str
    driver_ids: tuple[DriverId, ...] = ()


class DataGap(DomainModel):
    """A stream that went silent, as reported by a ``DataGapDetected`` event."""

    stream: str
    detector: str
    affected_driver_id: DriverId | None
    last_seen_utc: UtcDatetime | None
    detected_utc: UtcDatetime


class WeatherState(DomainModel):
    """Latest weather observation."""

    air_temp_c: FieldValue[float] = NOT_YET
    track_temp_c: FieldValue[float] = NOT_YET
    humidity_pct: FieldValue[float] = NOT_YET
    pressure_hpa: FieldValue[float] = NOT_YET
    rainfall: FieldValue[bool] = NOT_YET
    wind_speed_mps: FieldValue[float] = NOT_YET
    wind_direction_deg: FieldValue[float] = NOT_YET


class CarState(DomainModel):
    """What is known about one car.

    Attributes:
        driver_id: Driver.
        laps_completed: Highest lap number completed so far.
        line_times: Completion time of each completed lap (lap number -> UTC).
        last_lap_time_ms: Time of the last completed lap.
        position: Running position as reported by a source.
        order_at_line: Running order at the timing line (derived).
        gap_to_leader_at_line_ms: Time behind the leader's crossing of the same lap
            (derived).
        laps_down_at_line: Laps behind the leader at the car's last crossing
            (derived).
        interval_to_ahead_at_line_ms: Time behind the car ahead's crossing of the
            same lap (derived).
        gap_to_leader_ms, interval_to_ahead_ms, laps_down: As reported by an
            interval feed.
        in_pit_lane: Whether the car is in the pit lane.
        pit_stops: Completed pit-lane visits seen (pit exits).
        last_pit_lane_ms: Pit-lane time of the last visit.
        stint_number, compound, is_new_set: Current tyre stint.
        stint_start_lap: First lap of the current stint.
        tyre_age_at_stint_start: Laps already on the set when the stint began.
        tyre_age_laps: Laps on the current set (derived).
        compounds_used: Compounds on which the car completed a lap, lap 1 included, in order.
        tyre_history_doubtful: A stint on another compound began without a pit exit after
            the car had completed a lap on the previous one: one of the two is wrong.
        stint_start_pit_stops: :attr:`pit_stops` when the current stint began.
        retired_utc, retirement_reason: Set once a retirement is seen.
        penalties: Penalties issued, with their serving time once seen.
    """

    driver_id: DriverId
    laps_completed: int = Field(default=0, ge=0)
    line_times: dict[int, UtcDatetime] = Field(default_factory=dict)
    last_lap_time_ms: FieldValue[int] = NOT_YET
    position: FieldValue[int] = NOT_YET
    order_at_line: FieldValue[int] = NOT_YET
    gap_to_leader_at_line_ms: FieldValue[int] = NOT_YET
    laps_down_at_line: FieldValue[int] = NOT_YET
    interval_to_ahead_at_line_ms: FieldValue[int] = NOT_YET
    gap_to_leader_ms: FieldValue[int] = NOT_YET
    interval_to_ahead_ms: FieldValue[int] = NOT_YET
    laps_down: FieldValue[int] = NOT_YET
    in_pit_lane: FieldValue[bool] = NOT_YET
    pit_stops: int = Field(default=0, ge=0)
    last_pit_lane_ms: FieldValue[int] = NOT_YET
    stint_number: FieldValue[int] = NOT_YET
    compound: FieldValue[NominalCompound] = NOT_YET
    is_new_set: FieldValue[bool] = NOT_YET
    stint_start_lap: int | None = None
    tyre_age_at_stint_start: FieldValue[int] = NOT_YET
    tyre_age_laps: FieldValue[int] = NOT_YET
    compounds_used: tuple[NominalCompound, ...] = ()
    tyre_history_doubtful: bool = False
    stint_start_pit_stops: int | None = None
    retired_utc: UtcDatetime | None = None
    retirement_reason: str | None = None
    penalties: tuple[PenaltyRecord, ...] = ()


class RaceState(DomainModel):
    """The state of one session after ``seq`` events.

    Attributes:
        schema_version: :data:`STATE_SCHEMA_VERSION`.
        session_id: Session.
        seq: Number of events applied.
        as_of_utc: Event time of the last event applied.
        session_phase: Session phase.
        track_status: Track status.
        weather: Latest weather.
        cars: Per-driver state.
        leader_laps: Most laps completed by any car.
        leader_line_times: First completion time of each lap by any car.
        race_control: Race-control messages applied, in order.
        stream_last_seen: Latest event time per source stream
            (``provider/endpoint``).
        data_gaps: Data gaps reported.
    """

    schema_version: int = STATE_SCHEMA_VERSION
    session_id: SessionId
    seq: int = Field(default=0, ge=0)
    as_of_utc: UtcDatetime | None = None
    session_phase: FieldValue[SessionPhase] = NOT_YET
    track_status: FieldValue[TrackStatus] = NOT_YET
    weather: WeatherState = WeatherState()
    cars: dict[DriverId, CarState] = Field(default_factory=dict)
    leader_laps: int = Field(default=0, ge=0)
    leader_line_times: dict[int, UtcDatetime] = Field(default_factory=dict)
    race_control: tuple[RaceControlEntry, ...] = ()
    stream_last_seen: dict[str, UtcDatetime] = Field(default_factory=dict)
    data_gaps: tuple[DataGap, ...] = ()


def initial_state(session_id: str, driver_ids: Iterable[str] = ()) -> RaceState:
    """Return the state of a session before any event.

    Args:
        session_id: Session.
        driver_ids: The session's entry list, if known. Cars seen in events but not
            listed are added when first seen.

    Returns:
        An empty state.
    """
    cars = {driver_id: CarState(driver_id=driver_id) for driver_id in sorted(set(driver_ids))}
    return RaceState(session_id=session_id, cars=cars)


def state_hash(state: RaceState) -> str:
    """Return the SHA-256 of a state's canonical JSON.

    Args:
        state: A race state.

    Returns:
        Hex digest. Equal states give equal hashes on any machine.
    """
    content = json.dumps(
        state.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(content.encode("ascii")).hexdigest()


def latest_time(*values: datetime | None) -> datetime | None:
    """Return the latest of the given times, ignoring ``None``."""
    present = [v for v in values if v is not None]
    return max(present) if present else None


__all__ = [
    "NOT_YET",
    "STATE_SCHEMA_VERSION",
    "CarState",
    "DataGap",
    "PenaltyRecord",
    "RaceControlEntry",
    "RaceState",
    "WeatherState",
    "initial_state",
    "latest_time",
    "state_hash",
]
