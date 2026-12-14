"""Models of Jolpica (Ergast-compatible) JSON responses.

These are provider types: they stay inside ``apex.sources.jolpica``. Numbers arrive
as strings and are coerced. Unknown extra fields are ignored here because the raw
response is preserved unchanged in the raw store.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _JModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)


class JLocation(_JModel):
    """Circuit location."""

    lat: float | None = None
    long: float | None = None
    locality: str | None = None
    country: str | None = None


class JCircuit(_JModel):
    """A circuit."""

    circuit_id: str = Field(alias="circuitId", min_length=1)
    circuit_name: str = Field(alias="circuitName", min_length=1)
    location: JLocation | None = Field(default=None, alias="Location")


class JSessionTime(_JModel):
    """Date and optional UTC time (``HH:MM:SSZ``) of a session."""

    date: date
    time: str | None = None


class JDriver(_JModel):
    """A driver."""

    driver_id: str = Field(alias="driverId", min_length=1)
    given_name: str = Field(alias="givenName", min_length=1)
    family_name: str = Field(alias="familyName", min_length=1)
    code: str | None = None
    permanent_number: int | None = Field(default=None, alias="permanentNumber")
    date_of_birth: date | None = Field(default=None, alias="dateOfBirth")
    nationality: str | None = None


class JConstructor(_JModel):
    """A constructor."""

    constructor_id: str = Field(alias="constructorId", min_length=1)
    name: str = Field(min_length=1)
    nationality: str | None = None


class JEntry(_JModel):
    """The identity part of a race, qualifying or sprint result row."""

    number: int
    driver: JDriver = Field(alias="Driver")
    constructor: JConstructor = Field(alias="Constructor")


SESSION_KEYS = (
    "FirstPractice",
    "SecondPractice",
    "ThirdPractice",
    "Qualifying",
    "Sprint",
    "SprintShootout",
    "SprintQualifying",
)
"""Race-object keys that describe non-race sessions."""

RESULT_KEYS = ("Results", "QualifyingResults", "SprintResults")
"""Race-object keys holding result rows."""


class JRace(_JModel):
    """A race weekend (schedule entry), optionally with one kind of result rows."""

    season: int
    round: int
    race_name: str = Field(alias="raceName", min_length=1)
    circuit: JCircuit = Field(alias="Circuit")
    date: date
    time: str | None = None
    first_practice: JSessionTime | None = Field(default=None, alias="FirstPractice")
    second_practice: JSessionTime | None = Field(default=None, alias="SecondPractice")
    third_practice: JSessionTime | None = Field(default=None, alias="ThirdPractice")
    qualifying: JSessionTime | None = Field(default=None, alias="Qualifying")
    sprint: JSessionTime | None = Field(default=None, alias="Sprint")
    sprint_shootout: JSessionTime | None = Field(default=None, alias="SprintShootout")
    sprint_qualifying: JSessionTime | None = Field(default=None, alias="SprintQualifying")


class JTime(_JModel):
    """Race time of a result row: total ``millis`` and display text (``+5.123``)."""

    millis: int | None = Field(default=None, ge=0)
    time: str | None = None


class JResult(JEntry):
    """A race or sprint result row."""

    position: int | None = None
    position_text: str = Field(alias="positionText", min_length=1)
    points: float | None = Field(default=None, ge=0)
    grid: int | None = Field(default=None, ge=0)
    laps: int | None = Field(default=None, ge=0)
    status: str | None = None
    time: JTime | None = Field(default=None, alias="Time")


class JQualifyingResult(JEntry):
    """A qualifying result row; phase times are ``M:SS.mmm`` text."""

    position: int | None = None
    q1: str | None = Field(default=None, alias="Q1")
    q2: str | None = Field(default=None, alias="Q2")
    q3: str | None = Field(default=None, alias="Q3")


class JLapTiming(_JModel):
    """One driver's lap: position at the end of the lap and lap time text."""

    driver_id: str = Field(alias="driverId", min_length=1)
    position: int | None = None
    time: str | None = None


class JLap(_JModel):
    """All drivers' timings for one lap number."""

    number: int = Field(ge=1)
    timings: list[JLapTiming] = Field(alias="Timings")


class JPitStop(_JModel):
    """A pit stop: lap, stop number, local time of day and duration text."""

    driver_id: str = Field(alias="driverId", min_length=1)
    lap: int = Field(ge=1)
    stop: int = Field(ge=1)
    time: str = Field(min_length=1)
    duration: str | None = None


class JPage(_JModel):
    """Paging fields of ``MRData``."""

    limit: int
    offset: int
    total: int


def mrdata(document: dict[str, Any]) -> dict[str, Any]:
    """Return the ``MRData`` object of a response document.

    Raises:
        ValueError: If it is missing or not an object.
    """
    data = document.get("MRData")
    if not isinstance(data, dict):
        raise ValueError("response has no MRData object")
    return data
