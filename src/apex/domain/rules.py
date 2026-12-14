"""Per-season sporting rules, loaded from ``config/regulations/<year>.toml``.

Rules are configuration, never hard-coded, because they change between seasons
(points, sprint format, tyre rules) and occasionally for single events.

Every section cites keys from the file's ``[sources]`` table. A rule value that could
not be verified is left out (``None``) and explained in ``[unknown]``; it is never
filled in from memory.
"""

from __future__ import annotations

import itertools
import tomllib
from pathlib import Path
from typing import Annotated, Self

from pydantic import AnyHttpUrl, Field, model_validator

from apex.core.ids import Slug
from apex.domain.base import DomainModel
from apex.domain.enums import EventFormat, RegulationEra
from apex.domain.identifiers import MAX_YEAR, MIN_YEAR

SourceKeys = Annotated[tuple[str, ...], Field(min_length=1)]


def era_for_year(year: int) -> RegulationEra | None:
    """Return the technical-regulation era of a season, or ``None`` before 2017.

    Args:
        year: Championship year.

    Returns:
        The era, or ``None`` for seasons APEX does not classify.
    """
    if year >= 2026:
        return RegulationEra.ERA_2026
    if year >= 2022:
        return RegulationEra.ERA_2022_2025
    if year >= 2017:
        return RegulationEra.ERA_2017_2021
    return None


def _strictly_decreasing_positive(values: tuple[int, ...], label: str) -> None:
    if any(v <= 0 for v in values):
        raise ValueError(f"{label} points must be positive")
    if any(a <= b for a, b in itertools.pairwise(values)):
        raise ValueError(f"{label} points must be strictly decreasing")


class SprintRules(DomainModel):
    """Sprint weekend format; ``format`` is ``None`` in seasons without sprints."""

    format: EventFormat | None = None
    sources: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _sprint_format(self) -> Self:
        if self.format is EventFormat.CONVENTIONAL:
            raise ValueError("sprint.format must be a sprint format")
        if self.format is not None and not self.sources:
            raise ValueError("sprint.format needs sources")
        return self


class PointsRules(DomainModel):
    """Championship points."""

    race: tuple[int, ...] = Field(min_length=1)
    sprint: tuple[int, ...] = ()
    fastest_lap_bonus: int = Field(ge=0)
    fastest_lap_bonus_max_position: int | None = Field(default=None, ge=1)
    sources: SourceKeys

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        _strictly_decreasing_positive(self.race, "race")
        _strictly_decreasing_positive(self.sprint, "sprint")
        if (self.fastest_lap_bonus > 0) != (self.fastest_lap_bonus_max_position is not None):
            raise ValueError(
                "fastest_lap_bonus_max_position is required exactly when a bonus exists"
            )
        return self


class TyreRules(DomainModel):
    """Race tyre-usage rules."""

    dry_race_min_distinct_compounds: int | None = Field(default=None, ge=1)
    top10_start_on_q2_tyres: bool | None = None
    sources: SourceKeys


class EventOverride(DomainModel):
    """A rule that applies only at one circuit in this season."""

    circuit_id: Slug
    min_dry_tyre_sets_in_race: int | None = Field(default=None, ge=1)
    sources: SourceKeys


class SeasonRules(DomainModel):
    """Sporting rules of one season."""

    season: int = Field(ge=MIN_YEAR, le=MAX_YEAR)
    regulation_era: RegulationEra
    sprint: SprintRules = SprintRules()
    points: PointsRules
    tyres: TyreRules
    event_overrides: tuple[EventOverride, ...] = ()
    sources: dict[str, AnyHttpUrl] = Field(min_length=1)
    unknown: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> Self:
        expected_era = era_for_year(self.season)
        if self.regulation_era is not expected_era:
            raise ValueError(f"season {self.season} belongs to era {expected_era}")
        if self.sprint.format is None and self.points.sprint:
            raise ValueError("sprint points given for a season without sprints")
        if self.sprint.format is not None and not self.points.sprint:
            raise ValueError("a season with sprints needs sprint points")
        cited = (
            set(self.sprint.sources)
            | set(self.points.sources)
            | set(self.tyres.sources)
            | {key for override in self.event_overrides for key in override.sources}
        )
        missing = cited - set(self.sources)
        if missing:
            raise ValueError(f"cited sources not defined in [sources]: {sorted(missing)}")
        for name in ("dry_race_min_distinct_compounds", "top10_start_on_q2_tyres"):
            path = f"tyres.{name}"
            if (getattr(self.tyres, name) is None) != (path in self.unknown):
                raise ValueError(f"{path} must be valued or listed in [unknown], not both")
        return self

    def override_for(self, circuit_id: str) -> EventOverride | None:
        """Return the override for a circuit in this season, if any."""
        return next((o for o in self.event_overrides if o.circuit_id == circuit_id), None)


def parse_season_rules(text: str) -> SeasonRules:
    """Parse and validate one season's rules from TOML text.

    Args:
        text: TOML document.

    Returns:
        Validated rules.

    Raises:
        tomllib.TOMLDecodeError: If the TOML is malformed.
        pydantic.ValidationError: If the rules are invalid.
    """
    return SeasonRules.model_validate(tomllib.loads(text))


def load_season_rules(directory: Path) -> dict[int, SeasonRules]:
    """Load every ``<year>.toml`` in ``directory``.

    Args:
        directory: Folder containing the season files.

    Returns:
        Rules keyed by season.

    Raises:
        ValueError: If a file's name does not match its ``season``.
    """
    rules: dict[int, SeasonRules] = {}
    for path in sorted(directory.glob("*.toml")):
        season_rules = parse_season_rules(path.read_text(encoding="utf-8"))
        if path.stem != str(season_rules.season):
            raise ValueError(f"{path.name} declares season {season_rules.season}")
        rules[season_rules.season] = season_rules
    return rules
