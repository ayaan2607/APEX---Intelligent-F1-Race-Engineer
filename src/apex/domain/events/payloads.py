"""Typed payloads, one per :class:`EventType`.

Rules enforced by :class:`Payload`:

* A field may be ``None`` only when ``unknown_reasons`` explains why, unless the
  field is listed in ``NOT_APPLICABLE_WHEN_NONE`` (``None`` then means "does not
  apply", e.g. no deletion reason for a lap that was not deleted).
* A field cannot be both valued and listed as unknown.

Class-level metadata used by the envelope:

* ``DRIVER_SCOPED``: the envelope must (or must not) carry a ``driver_id``.
* ``LAP_REQUIRED``: the envelope must carry a ``lap``.
* ``NATURAL_KEY``: field names, on the envelope (``session_id``, ``driver_id``,
  ``lap``, ``event_time_utc``) or the payload, that identify the event within a
  provider endpoint. They feed the deterministic ``event_id``.
* ``PROVISIONAL``: the payload shape is expected to change.

Durations are integer milliseconds.
"""

from __future__ import annotations

from typing import ClassVar, Literal, Self

from pydantic import Field, model_validator

from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import (
    NominalCompound,
    PenaltyType,
    SessionPhase,
    TrackStatus,
    UnknownReason,
)
from apex.domain.events.types import EventType
from apex.domain.identifiers import DriverId

_META_FIELDS = frozenset({"kind", "unknown_reasons"})

DurationMs = int


class Payload(DomainModel):
    """Base class for event payloads."""

    unknown_reasons: dict[str, UnknownReason] = Field(default_factory=dict)

    DRIVER_SCOPED: ClassVar[bool] = False
    LAP_REQUIRED: ClassVar[bool] = False
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("session_id", "event_time_utc")
    NOT_APPLICABLE_WHEN_NONE: ClassVar[frozenset[str]] = frozenset()
    PROVISIONAL: ClassVar[bool] = False

    @model_validator(mode="after")
    def _unknowns_are_explained(self) -> Self:
        fields = set(type(self).model_fields) - _META_FIELDS
        for name in self.unknown_reasons:
            if name not in fields:
                raise ValueError(f"unknown_reasons names {name!r}, which is not a payload field")
            if getattr(self, name) is not None:
                raise ValueError(f"field {name!r} has a value but is also marked unknown")
        for name in fields:
            if (
                getattr(self, name) is None
                and name not in self.unknown_reasons
                and name not in self.NOT_APPLICABLE_WHEN_NONE
            ):
                raise ValueError(
                    f"field {name!r} is None without a reason in unknown_reasons; "
                    "unknown values must be explicit"
                )
        return self


class SessionStatusChanged(Payload):
    """Session phase changed (started, aborted, finished, ...)."""

    kind: Literal[EventType.SESSION_STATUS_CHANGED] = EventType.SESSION_STATUS_CHANGED
    status: SessionPhase
    raw_status: str
    NATURAL_KEY = ("session_id", "event_time_utc", "raw_status")


class TrackStatusChanged(Payload):
    """Track status changed (green, yellow, SC, VSC, red)."""

    kind: Literal[EventType.TRACK_STATUS_CHANGED] = EventType.TRACK_STATUS_CHANGED
    status: TrackStatus | None
    raw_code: str
    raw_message: str | None
    NATURAL_KEY = ("session_id", "event_time_utc", "raw_code")
    NOT_APPLICABLE_WHEN_NONE = frozenset({"raw_message"})


class RaceControlMessage(Payload):
    """A race-control message, preserved verbatim."""

    kind: Literal[EventType.RACE_CONTROL_MESSAGE] = EventType.RACE_CONTROL_MESSAGE
    category: str
    message: str
    flag: str | None = None
    scope: str | None = None
    sector: int | None = Field(default=None, ge=1)
    driver_ids: tuple[DriverId, ...] = ()
    NATURAL_KEY = ("session_id", "event_time_utc", "category", "message")
    NOT_APPLICABLE_WHEN_NONE = frozenset({"flag", "scope", "sector"})


class LapCompleted(Payload):
    """A driver crossed the line, completing envelope ``lap``."""

    kind: Literal[EventType.LAP_COMPLETED] = EventType.LAP_COMPLETED
    lap_time_ms: DurationMs | None = Field(gt=0)
    sector_1_ms: DurationMs | None = Field(gt=0)
    sector_2_ms: DurationMs | None = Field(gt=0)
    sector_3_ms: DurationMs | None = Field(gt=0)
    is_pit_in_lap: bool | None
    is_pit_out_lap: bool | None
    deleted: bool | None
    deletion_reason: str | None = None
    position: int | None = Field(ge=1)
    DRIVER_SCOPED = True
    LAP_REQUIRED = True
    NATURAL_KEY = ("session_id", "driver_id", "lap")
    NOT_APPLICABLE_WHEN_NONE = frozenset({"deletion_reason"})


class SectorCompleted(Payload):
    """A driver completed a sector of envelope ``lap``."""

    kind: Literal[EventType.SECTOR_COMPLETED] = EventType.SECTOR_COMPLETED
    sector: int = Field(ge=1, le=3)
    sector_time_ms: DurationMs | None = Field(gt=0)
    DRIVER_SCOPED = True
    LAP_REQUIRED = True
    NATURAL_KEY = ("session_id", "driver_id", "lap", "sector")


class PositionChanged(Payload):
    """A driver's running position changed."""

    kind: Literal[EventType.POSITION_CHANGED] = EventType.POSITION_CHANGED
    position: int = Field(ge=1)
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc", "position")


class IntervalUpdate(Payload):
    """Gap to the leader and interval to the car ahead.

    Lapped cars are reported by laps (``laps_down``); their millisecond gap is then
    usually not provided and must be marked unknown.
    """

    kind: Literal[EventType.INTERVAL_UPDATE] = EventType.INTERVAL_UPDATE
    gap_to_leader_ms: DurationMs | None = Field(ge=0)
    interval_to_ahead_ms: DurationMs | None = Field(ge=0)
    laps_down: int | None = Field(ge=0)
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc")


class PitEntry(Payload):
    """A driver entered the pit lane."""

    kind: Literal[EventType.PIT_ENTRY] = EventType.PIT_ENTRY
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc")


class PitExit(Payload):
    """A driver left the pit lane."""

    kind: Literal[EventType.PIT_EXIT] = EventType.PIT_EXIT
    pit_lane_duration_ms: DurationMs | None = Field(gt=0)
    stationary_duration_ms: DurationMs | None = Field(gt=0)
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc")


class StintStarted(Payload):
    """A driver started a stint on a tyre set."""

    kind: Literal[EventType.STINT_STARTED] = EventType.STINT_STARTED
    stint_number: int = Field(ge=1)
    compound: NominalCompound | None
    raw_compound: str | None
    tyre_age_laps_at_start: int | None = Field(ge=0)
    is_new_set: bool | None
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "stint_number")


class PenaltyIssued(Payload):
    """A penalty was issued to a driver."""

    kind: Literal[EventType.PENALTY_ISSUED] = EventType.PENALTY_ISSUED
    penalty_type: PenaltyType
    seconds: int | None = Field(default=None, gt=0)
    reason: str | None
    source_message: str
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc", "penalty_type")
    NOT_APPLICABLE_WHEN_NONE = frozenset({"seconds"})

    @model_validator(mode="after")
    def _seconds_for_time_penalties(self) -> Self:
        if (
            self.penalty_type is PenaltyType.TIME
            and self.seconds is None
            and "seconds" not in self.unknown_reasons
        ):
            raise ValueError("a time penalty needs seconds or an unknown reason")
        return self


class PenaltyServed(Payload):
    """A driver served a penalty."""

    kind: Literal[EventType.PENALTY_SERVED] = EventType.PENALTY_SERVED
    penalty_type: PenaltyType | None
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc")


class CarRetired(Payload):
    """A driver retired from the session."""

    kind: Literal[EventType.CAR_RETIRED] = EventType.CAR_RETIRED
    reason: str | None
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id")


class WeatherObserved(Payload):
    """A weather observation at the track."""

    kind: Literal[EventType.WEATHER_OBSERVED] = EventType.WEATHER_OBSERVED
    air_temp_c: float | None
    track_temp_c: float | None
    humidity_pct: float | None = Field(ge=0, le=100)
    pressure_hpa: float | None = Field(gt=0)
    rainfall: bool | None
    wind_speed_mps: float | None = Field(ge=0)
    wind_direction_deg: float | None = Field(ge=0, le=360)


class Overtake(Payload):
    """Envelope ``driver_id`` overtook ``overtaken_driver_id``."""

    kind: Literal[EventType.OVERTAKE] = EventType.OVERTAKE
    overtaken_driver_id: DriverId
    position: int | None = Field(ge=1)
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "event_time_utc", "overtaken_driver_id")


class TelemetryBatch(Payload):
    """Aggregated car telemetry over a time window. Raw samples go to Parquet."""

    kind: Literal[EventType.TELEMETRY_BATCH] = EventType.TELEMETRY_BATCH
    window_start_utc: UtcDatetime
    window_end_utc: UtcDatetime
    sample_count: int = Field(ge=0)
    mean_speed_kph: float | None = Field(ge=0)
    max_speed_kph: float | None = Field(ge=0)
    full_throttle_fraction: float | None = Field(ge=0, le=1)
    braking_fraction: float | None = Field(ge=0, le=1)
    drs_open_fraction: float | None = Field(ge=0, le=1)
    DRIVER_SCOPED = True
    NATURAL_KEY = ("session_id", "driver_id", "window_start_utc", "window_end_utc")
    PROVISIONAL = True

    @model_validator(mode="after")
    def _window_order(self) -> Self:
        if self.window_end_utc < self.window_start_utc:
            raise ValueError("window_end_utc must not precede window_start_utc")
        return self


class DataGapDetected(Payload):
    """APEX detected that an expected stream went silent.

    Session-wide gaps use a session-level envelope; per-car gaps are reported via
    ``affected_driver_id`` because the gap concerns a driver, not an action by one.
    """

    kind: Literal[EventType.DATA_GAP_DETECTED] = EventType.DATA_GAP_DETECTED
    stream: str
    detector: str
    affected_driver_id: DriverId | None = None
    last_seen_utc: UtcDatetime | None
    NATURAL_KEY = ("session_id", "event_time_utc", "stream", "affected_driver_id")
    NOT_APPLICABLE_WHEN_NONE = frozenset({"affected_driver_id"})


class Heartbeat(Payload):
    """Source liveness signal."""

    kind: Literal[EventType.HEARTBEAT] = EventType.HEARTBEAT
