"""Reference entities: seasons, circuits, teams, drivers, events and sessions.

For reference data, ``None`` means "not provided by the source"; this is documented
per column in ``docs/data_dictionary/ref.md``. Observations (events) are stricter and
carry an explicit reason for every unknown value.
"""

from __future__ import annotations

import re
import zoneinfo
from datetime import date
from typing import Annotated, Self

from pydantic import Field, StringConstraints, field_validator, model_validator

from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import (
    EntityType,
    EventFormat,
    NominalCompound,
    Provider,
    RegulationEra,
    SessionLifecycle,
    SessionType,
)
from apex.domain.identifiers import (
    MAX_ROUND,
    MAX_YEAR,
    MIN_YEAR,
    CircuitId,
    DriverId,
    EventId,
    LayoutId,
    LineageId,
    SessionId,
    TeamId,
    make_event_id,
    make_session_id,
)

Year = Annotated[int, Field(ge=MIN_YEAR, le=MAX_YEAR)]
CarNumber = Annotated[int, Field(ge=1, le=99)]
NonEmpty = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]

PIRELLI_COMPOUND_PATTERN = (
    r"^(?:C[0-6]|HYPERSOFT|ULTRASOFT|SUPERSOFT|SOFT|MEDIUM|HARD|SUPERHARD"
    r"|INTERMEDIATE|WET)$"
)
"""C-numbers (2019 onwards) and the 2018 marketed compound names."""


class Season(DomainModel):
    """A championship season."""

    year: Year
    regulation_era: RegulationEra | None = None


class Circuit(DomainModel):
    """A circuit (venue). Layout changes are modelled by :class:`CircuitLayout`."""

    circuit_id: CircuitId
    name: NonEmpty
    locality: str | None = None
    country: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: str | None = None

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str | None) -> str | None:
        if value is not None and value not in zoneinfo.available_timezones():
            raise ValueError(f"unknown IANA timezone {value!r}")
        return value


class CircuitLayout(DomainModel):
    """A track configuration valid over a range of seasons."""

    layout_id: LayoutId
    circuit_id: CircuitId
    name: NonEmpty
    valid_from_year: Year
    valid_to_year: Year | None = None
    length_m: int | None = Field(default=None, gt=0)
    corners: int | None = Field(default=None, gt=0)
    pit_lane_length_m: int | None = Field(default=None, gt=0)
    pit_speed_limit_kph: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _year_range(self) -> Self:
        if self.valid_to_year is not None and self.valid_to_year < self.valid_from_year:
            raise ValueError("valid_to_year must not precede valid_from_year")
        return self


class Team(DomainModel):
    """A constructor entity. Each rebrand is a separate team linked by ``lineage_id``."""

    team_id: TeamId
    name: NonEmpty
    lineage_id: LineageId


class TeamSeason(DomainModel):
    """A team's participation in one season."""

    team_id: TeamId
    year: Year
    display_name: NonEmpty
    power_unit: str | None = None


class Driver(DomainModel):
    """A driver."""

    driver_id: DriverId
    given_name: NonEmpty
    family_name: NonEmpty
    code: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    nationality: str | None = None
    date_of_birth: date | None = None
    permanent_number: CarNumber | None = None


class Event(DomainModel):
    """A championship round (Grand Prix weekend)."""

    event_id: EventId
    year: Year
    round: int = Field(ge=1, le=MAX_ROUND)
    name: NonEmpty
    circuit_id: CircuitId
    layout_id: LayoutId | None = None
    format: EventFormat
    race_start_utc: UtcDatetime | None = None

    @model_validator(mode="after")
    def _id_matches(self) -> Self:
        expected = make_event_id(self.year, self.round)
        if self.event_id != expected:
            raise ValueError(f"event_id {self.event_id!r} should be {expected!r}")
        return self


class Session(DomainModel):
    """A session within an event."""

    session_id: SessionId
    event_id: EventId
    session_type: SessionType
    lifecycle: SessionLifecycle
    scheduled_date: date | None = None
    start_utc: UtcDatetime | None = None
    end_utc: UtcDatetime | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        expected = make_session_id(self.event_id, self.session_type)
        if self.session_id != expected:
            raise ValueError(f"session_id {self.session_id!r} should be {expected!r}")
        if self.start_utc and self.end_utc and self.end_utc < self.start_utc:
            raise ValueError("end_utc must not precede start_utc")
        if self.start_utc and self.scheduled_date and self.start_utc.date() != self.scheduled_date:
            raise ValueError("scheduled_date must be the UTC date of start_utc")
        return self


class SessionEntry(DomainModel):
    """A driver's entry in a session, with team and car number."""

    session_id: SessionId
    driver_id: DriverId
    team_id: TeamId
    car_number: CarNumber


class CompoundAllocation(DomainModel):
    """Which Pirelli compound fills a tyre role at an event."""

    event_id: EventId
    role: NominalCompound
    pirelli_compound: Annotated[str, StringConstraints(pattern=PIRELLI_COMPOUND_PATTERN)] | None
    citation: NonEmpty

    @field_validator("citation")
    @classmethod
    def _citation_has_source(cls, value: str) -> str:
        if not re.search(r"https?://", value):
            raise ValueError("citation must include a source URL")
        return value


class SourceIdMapping(DomainModel):
    """Maps a provider's identifier to an APEX identifier."""

    provider: Provider
    entity_type: EntityType
    external_id: NonEmpty
    apex_id: NonEmpty
