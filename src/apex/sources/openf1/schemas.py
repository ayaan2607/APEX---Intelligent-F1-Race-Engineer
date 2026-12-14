"""Models of OpenF1 historical API records (https://openf1.org/docs/).

Provider types: they stay inside ``apex.sources.openf1``. Extra fields are ignored
here because the raw response is preserved unchanged in the raw store.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class _OModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class OSession(_OModel):
    """A session (``/v1/sessions``)."""

    session_key: int
    meeting_key: int
    session_name: str = Field(min_length=1)
    session_type: str | None = None
    date_start: datetime
    date_end: datetime | None = None
    year: int
    is_cancelled: bool | None = None
    country_name: str | None = None
    location: str | None = None


class ODriver(_OModel):
    """A driver as entered in one session (``/v1/drivers``)."""

    session_key: int
    driver_number: int
    name_acronym: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    full_name: str | None = None
    broadcast_name: str | None = None
    team_name: str | None = None


class OLap(_OModel):
    """A lap (``/v1/laps``)."""

    session_key: int
    driver_number: int
    lap_number: int
    date_start: datetime | None = None
    lap_duration: float | None = None
    duration_sector_1: float | None = None
    duration_sector_2: float | None = None
    duration_sector_3: float | None = None
    i1_speed: float | None = None
    i2_speed: float | None = None
    st_speed: float | None = None
    is_pit_out_lap: bool | None = None


class OStint(_OModel):
    """A stint (``/v1/stints``)."""

    session_key: int
    driver_number: int
    stint_number: int
    compound: str | None = None
    lap_start: int | None = None
    lap_end: int | None = None
    tyre_age_at_start: int | None = None


class OPit(_OModel):
    """A pit-lane visit (``/v1/pit``)."""

    session_key: int
    driver_number: int
    date: datetime
    lap_number: int | None = None
    lane_duration: float | None = None
    stop_duration: float | None = None


class OWeather(_OModel):
    """A weather reading (``/v1/weather``)."""

    session_key: int
    date: datetime
    air_temperature: float | None = None
    track_temperature: float | None = None
    humidity: float | None = None
    pressure: float | None = None
    rainfall: int | None = None
    wind_direction: int | None = None
    wind_speed: float | None = None


class ORaceControl(_OModel):
    """A race-control message (``/v1/race_control``)."""

    session_key: int
    date: datetime
    category: str | None = None
    flag: str | None = None
    scope: str | None = None
    sector: int | None = None
    driver_number: int | None = None
    lap_number: int | None = None
    qualifying_phase: int | None = None
    message: str = Field(min_length=1)


Gap = float | str | None


class OSessionResult(_OModel):
    """A classification row (``/v1/session_result``).

    In qualifying, ``duration`` and ``gap_to_leader`` are lists for Q1, Q2 and Q3.
    """

    session_key: int
    driver_number: int
    position: int | None = None
    points: float | None = None
    number_of_laps: int | None = None
    dnf: bool | None = None
    dns: bool | None = None
    dsq: bool | None = None
    duration: float | list[float | None] | None = None
    gap_to_leader: Gap | list[Gap] = None


class OStartingGrid(_OModel):
    """A starting-grid row (``/v1/starting_grid``)."""

    session_key: int
    driver_number: int
    position: int
    lap_duration: float | None = None
