"""Circuit time zones, loaded from ``config/reference/circuit_timezones.toml``.

Jolpica gives pit-stop times as local time of day; converting them to UTC needs
the circuit's IANA time zone, which no source used by APEX provides.
"""

from __future__ import annotations

import tomllib
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AnyHttpUrl, Field, model_validator

from apex.core.ids import Slug
from apex.domain.base import DomainModel


class CircuitTimezones(DomainModel):
    """Circuit ID to IANA zone name, with the cited source."""

    circuits: dict[Slug, str] = Field(default_factory=dict)
    sources: dict[str, AnyHttpUrl] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _zones_exist(self) -> Self:
        if not self.sources:
            raise ValueError("circuit time zones must cite a source")
        for circuit_id, name in self.circuits.items():
            try:
                ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError(f"{circuit_id}: unknown time zone {name!r}") from exc
        return self

    def zone(self, circuit_id: str) -> ZoneInfo | None:
        """Return the circuit's zone, or ``None`` if it is not curated."""
        name = self.circuits.get(circuit_id)
        return ZoneInfo(name) if name is not None else None


def parse_timezones(text: str) -> CircuitTimezones:
    """Parse and validate circuit time zone TOML.

    Raises:
        tomllib.TOMLDecodeError: If the TOML is malformed.
        pydantic.ValidationError: If a zone is unknown or no source is cited.
    """
    return CircuitTimezones.model_validate(tomllib.loads(text))
