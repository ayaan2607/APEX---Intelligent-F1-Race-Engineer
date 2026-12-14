"""Session timing observations: results, laps, stints, pit stops, weather, race control.

Every model holds values as observed by a provider. ``None`` means the provider did
not report the value; nothing is filled in or estimated here. Durations are seconds
as reported (the providers give millisecond precision); speeds are km/h.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Self

from pydantic import Field, model_validator

from apex.core.ids import deterministic_uuid
from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import NominalCompound
from apex.domain.identifiers import DriverId, SessionId

Seconds = Annotated[float, Field(ge=0)]
LapNumber = Annotated[int, Field(ge=1, le=200)]
Position = Annotated[int, Field(ge=1, le=99)]
CarNumber = Annotated[int, Field(ge=1, le=99)]


class SessionResult(DomainModel):
    """A driver's classification in a session.

    Attributes:
        duration_s: Race or sprint: total time; practice: best lap. ``None`` in
            qualifying, where the per-phase best laps are in ``q1_s``..``q3_s``.
        gap_to_leader_s: Gap in seconds; ``None`` when lapped (see
            ``laps_behind``) or not reported.
        gap_to_leader_raw: The gap exactly as the provider gave it (JSON text), so
            lapped and per-phase values are never lost.
    """

    session_id: SessionId
    driver_id: DriverId
    car_number: CarNumber
    position: Position | None = None
    points: float | None = Field(default=None, ge=0)
    number_of_laps: int | None = Field(default=None, ge=0)
    dnf: bool | None = None
    dns: bool | None = None
    dsq: bool | None = None
    duration_s: Seconds | None = None
    q1_s: Seconds | None = None
    q2_s: Seconds | None = None
    q3_s: Seconds | None = None
    gap_to_leader_s: Seconds | None = None
    laps_behind: int | None = Field(default=None, ge=1)
    gap_to_leader_raw: str | None = None
    position_text: str | None = None
    status_raw: str | None = None
    grid: int | None = Field(default=None, ge=0, le=99)


class GridPosition(DomainModel):
    """A starting-grid row, attached to the session the provider keys it to.

    OpenF1 keys the grid to the qualifying (or sprint qualifying) session. Whether
    grid penalties are applied is not documented, so it is stored as listed.
    """

    session_id: SessionId
    driver_id: DriverId
    car_number: CarNumber
    position: Position
    qualifying_lap_s: Seconds | None = None


class Lap(DomainModel):
    """One timed lap.

    Attributes:
        position: Running position at the end of the lap (Jolpica only).
    """

    session_id: SessionId
    driver_id: DriverId
    lap_number: LapNumber
    start_utc: UtcDatetime | None = None
    lap_time_s: Seconds | None = None
    sector1_s: Seconds | None = None
    sector2_s: Seconds | None = None
    sector3_s: Seconds | None = None
    speed_i1_kph: float | None = Field(default=None, ge=0)
    speed_i2_kph: float | None = Field(default=None, ge=0)
    speed_trap_kph: float | None = Field(default=None, ge=0)
    is_pit_out_lap: bool | None = None
    position: Position | None = None


class Stint(DomainModel):
    """A run on one set of tyres.

    Attributes:
        compound_raw: Compound exactly as reported (e.g. ``SOFT``, ``UNKNOWN``).
        compound: The nominal compound, or ``None`` if the raw value is not one.
        tyre_age_at_start: Laps already on the set when the stint began.

    ``lap_end == lap_start - 1`` is how OpenF1 reports a stint in which no lap was
    completed; it is stored exactly as given.
    """

    session_id: SessionId
    driver_id: DriverId
    stint_number: int = Field(ge=1, le=20)
    compound_raw: str | None = None
    compound: NominalCompound | None = None
    lap_start: LapNumber | None = None
    lap_end: int | None = Field(default=None, ge=0, le=200)
    tyre_age_at_start: int | None = Field(default=None, ge=0)

    @property
    def is_empty(self) -> bool:
        """True when the provider reports no completed lap in this stint."""
        return (
            self.lap_start is not None
            and self.lap_end is not None
            and self.lap_end == self.lap_start - 1
        )

    @model_validator(mode="after")
    def _lap_order(self) -> Self:
        if (
            self.lap_start is not None
            and self.lap_end is not None
            and self.lap_end < self.lap_start - 1
        ):
            raise ValueError("lap_end must be at least lap_start - 1 (an empty stint)")
        return self


class PitStop(DomainModel):
    """A pit-lane visit.

    Attributes:
        lane_s: Time from pit entry to pit exit.
        stationary_s: Time stationary; OpenF1 reports it from the 2024 US Grand
            Prix onwards.
        stop_number: The driver's n-th stop (Jolpica).
        time_local_raw: The time of day exactly as Jolpica gives it (local time).
    """

    session_id: SessionId
    driver_id: DriverId
    time_utc: UtcDatetime
    lap_number: LapNumber | None = None
    lane_s: Seconds | None = None
    stationary_s: Seconds | None = None
    stop_number: int | None = Field(default=None, ge=1, le=20)
    time_local_raw: str | None = None


class WeatherSample(DomainModel):
    """A weather-station reading (about one per minute)."""

    session_id: SessionId
    time_utc: UtcDatetime
    air_temp_c: float | None = None
    track_temp_c: float | None = None
    humidity_pct: float | None = Field(default=None, ge=0, le=100)
    pressure_mbar: float | None = Field(default=None, gt=0)
    rainfall: int | None = Field(default=None, ge=0)
    wind_direction_deg: int | None = Field(default=None, ge=0, le=360)
    wind_speed_ms: float | None = Field(default=None, ge=0)


class RaceControlMessage(DomainModel):
    """A race-control message, stored as published."""

    session_id: SessionId
    time_utc: UtcDatetime
    category: str | None = None
    flag: str | None = None
    scope: str | None = None
    sector: int | None = Field(default=None, ge=1)
    driver_id: DriverId | None = None
    car_number: CarNumber | None = None
    lap_number: LapNumber | None = None
    qualifying_phase: int | None = Field(default=None, ge=1, le=3)
    message: str

    @property
    def message_id(self) -> uuid.UUID:
        """Deterministic identity: identical messages map to the same id."""
        return deterministic_uuid(
            "race_control",
            self.session_id,
            self.time_utc,
            self.category,
            self.flag,
            self.scope,
            self.sector,
            self.car_number,
            self.lap_number,
            self.qualifying_phase,
            self.message,
        )
