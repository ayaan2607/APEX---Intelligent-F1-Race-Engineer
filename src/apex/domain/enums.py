"""Closed vocabularies used across APEX.

Enum values are stable strings: they are persisted in PostgreSQL ``CHECK``
constraints and in serialised events, so renaming a value requires a migration and,
for events, a schema-version change.
"""

from __future__ import annotations

from enum import StrEnum


class Provider(StrEnum):
    """Origin of a record."""

    FASTF1 = "fastf1"
    OPENF1 = "openf1"
    JOLPICA = "jolpica"
    OPEN_METEO = "open_meteo"
    MANUAL = "manual"
    """Curated by hand from a cited public source."""
    APEX_DERIVED = "apex_derived"
    """Computed by APEX from other records (e.g. a detected data gap)."""


class SessionType(StrEnum):
    """Kind of session within an event.

    Naming across seasons is inconsistent, so adapters must map by meaning:

    * ``SQ`` is the session that sets the **sprint grid**: "Sprint Shootout" (2023)
      and "Sprint Qualifying" (2024 onwards).
    * ``S`` is the **sprint race**, including the 2021 race that F1 itself called
      "Sprint Qualifying".
    * ``Q`` is Grand Prix qualifying.
    """

    FP1 = "FP1"
    FP2 = "FP2"
    FP3 = "FP3"
    SQ = "SQ"
    S = "S"
    Q = "Q"
    R = "R"


class EventFormat(StrEnum):
    """Weekend format; determines which sessions are expected."""

    CONVENTIONAL = "conventional"
    """FP1, FP2, FP3, Q, R."""
    SPRINT_2021 = "sprint_2021"
    """2021-2022: FP1, Q, FP2, S, R (Friday qualifying sets the sprint grid)."""
    SPRINT_SHOOTOUT = "sprint_shootout"
    """2023: FP1, Q, SQ (shootout), S, R."""
    SPRINT_QUALIFYING = "sprint_qualifying"
    """2024 onwards: FP1, SQ, S, Q, R."""


EXPECTED_SESSIONS: dict[EventFormat, tuple[SessionType, ...]] = {
    EventFormat.CONVENTIONAL: (
        SessionType.FP1,
        SessionType.FP2,
        SessionType.FP3,
        SessionType.Q,
        SessionType.R,
    ),
    EventFormat.SPRINT_2021: (
        SessionType.FP1,
        SessionType.Q,
        SessionType.FP2,
        SessionType.S,
        SessionType.R,
    ),
    EventFormat.SPRINT_SHOOTOUT: (
        SessionType.FP1,
        SessionType.Q,
        SessionType.SQ,
        SessionType.S,
        SessionType.R,
    ),
    EventFormat.SPRINT_QUALIFYING: (
        SessionType.FP1,
        SessionType.SQ,
        SessionType.S,
        SessionType.Q,
        SessionType.R,
    ),
}
"""Sessions of each format in chronological order."""


class SessionLifecycle(StrEnum):
    """Schedule status of a session, set only from evidence."""

    SCHEDULED = "scheduled"
    """In the future."""
    COMPLETED = "completed"
    """Evidence (results or timing data) shows it took place."""
    CANCELLED = "cancelled"
    UNCONFIRMED = "unconfirmed"
    """In the past, but no source has yet confirmed it took place."""


class SessionPhase(StrEnum):
    """Live session status as reported by timing feeds."""

    INACTIVE = "inactive"
    STARTED = "started"
    ABORTED = "aborted"
    FINISHED = "finished"
    FINALISED = "finalised"
    ENDS = "ends"


class NominalCompound(StrEnum):
    """Tyre role at an event. Which Pirelli compound fills each dry role varies by event."""

    SOFT = "soft"
    MEDIUM = "medium"
    HARD = "hard"
    INTERMEDIATE = "intermediate"
    WET = "wet"


class TrackStatus(StrEnum):
    """Track status; the raw source code is always kept alongside."""

    GREEN = "green"
    YELLOW = "yellow"
    SAFETY_CAR = "safety_car"
    RED = "red"
    VSC = "vsc"
    VSC_ENDING = "vsc_ending"


class EventMode(StrEnum):
    """How an event reached APEX. Delayed historical data is never ``LIVE``."""

    LIVE = "live"
    REPLAY = "replay"
    SIMULATED = "simulated"


class RegulationEra(StrEnum):
    """Technical-regulation era; seasons in different eras are different regimes."""

    ERA_2017_2021 = "2017-2021"
    ERA_2022_2025 = "2022-2025"
    ERA_2026 = "2026-"


class UnknownReason(StrEnum):
    """Why a value is unknown. Unknown is never silently turned into a value."""

    NOT_PROVIDED_BY_SOURCE = "not_provided_by_source"
    """The source does not publish this field at all."""
    MISSING_IN_SOURCE_RECORD = "missing_in_source_record"
    """The source normally publishes it, but this record lacks it."""
    INVALID_SOURCE_VALUE = "invalid_source_value"
    """The source published a value that failed validation; original kept elsewhere."""
    NOT_YET_AVAILABLE = "not_yet_available"
    """Not knowable at this point in time."""
    CONFLICTING_SOURCES = "conflicting_sources"
    """Sources disagree and the conflict is unresolved."""
    NOT_OBSERVABLE = "not_observable"
    """No public source can observe it (e.g. fuel load)."""
    UNVERIFIED = "unverified"
    """Curated value that could not be verified against a cited source."""


class QualityFlag(StrEnum):
    """Quality annotations on an event."""

    ESTIMATED = "estimated"
    INTERPOLATED = "interpolated"
    CONFLICTING_SOURCES = "conflicting_sources"
    LATE = "late"
    PARTIAL = "partial"
    SOURCE_MARKED_INACCURATE = "source_marked_inaccurate"
    STINT_LAP_CORRECTED = "stint_lap_corrected"
    """The stint began one lap later than the source has it (:mod:`apex.domain.stints`)."""


class PenaltyType(StrEnum):
    """In-session penalty types."""

    TIME = "time"
    DRIVE_THROUGH = "drive_through"
    STOP_GO = "stop_go"
    GRID = "grid"
    DISQUALIFICATION = "disqualification"
    OTHER = "other"


class EntityType(StrEnum):
    """Reference entities that have provider identifiers."""

    CIRCUIT = "circuit"
    DRIVER = "driver"
    TEAM = "team"
    EVENT = "event"
    SESSION = "session"


class TelemetryKind(StrEnum):
    """A telemetry stream, named after its OpenF1 endpoint."""

    CAR_DATA = "car_data"
    """Speed, rpm, gear, throttle, brake and DRS, about 3.7 Hz."""
    LOCATION = "location"
    """Car position x/y/z on the circuit (units undocumented), about 3.7 Hz."""
