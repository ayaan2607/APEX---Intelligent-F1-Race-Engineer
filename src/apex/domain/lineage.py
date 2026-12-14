"""Team lineages, loaded from ``config/reference/team_lineage.toml``.

A lineage groups constructor entities that are one continuous entry under
different names (e.g. Toro Rosso → AlphaTauri → RB), so models can share
information across rebrands. Every lineage must cite sources.
"""

from __future__ import annotations

import tomllib
from typing import Annotated, Self

from pydantic import AnyHttpUrl, Field, model_validator

from apex.core.ids import Slug
from apex.domain.base import DomainModel


class Lineage(DomainModel):
    """One lineage."""

    lineage_id: Slug
    team_ids: Annotated[tuple[Slug, ...], Field(min_length=1)]
    sources: Annotated[tuple[str, ...], Field(min_length=1)]


class LineageMap(DomainModel):
    """All curated lineages."""

    lineage: tuple[Lineage, ...] = ()
    sources: dict[str, AnyHttpUrl] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> Self:
        seen: set[str] = set()
        for entry in self.lineage:
            if entry.lineage_id not in entry.team_ids:
                raise ValueError(f"lineage {entry.lineage_id!r} must be one of its team_ids")
            duplicates = seen & set(entry.team_ids)
            if duplicates:
                raise ValueError(f"teams in more than one lineage: {sorted(duplicates)}")
            seen |= set(entry.team_ids)
            missing = set(entry.sources) - set(self.sources)
            if missing:
                raise ValueError(f"cited sources not defined in [sources]: {sorted(missing)}")
        return self

    def lineage_of(self, team_id: str) -> str | None:
        """Return the curated lineage of a team, or ``None`` if not curated."""
        for entry in self.lineage:
            if team_id in entry.team_ids:
                return entry.lineage_id
        return None


def parse_lineage(text: str) -> LineageMap:
    """Parse and validate lineage TOML.

    Raises:
        tomllib.TOMLDecodeError: If the TOML is malformed.
        pydantic.ValidationError: If the content is invalid.
    """
    return LineageMap.model_validate(tomllib.loads(text))
