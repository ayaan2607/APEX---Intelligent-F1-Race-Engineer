"""The shape of every answer: data never travels without its label (decision U1)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from apex.domain.labels import DataLabel
from apex.streaming.labels import RunState
from apex.streaming.run_process import Kind


class Labelled[T](BaseModel):
    """An answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: DataLabel
    data: T


class Health(BaseModel):
    """Whether APEX works."""

    version: str
    database: Literal["ok"]
    schema_version: str
    active_run: UUID | None


class Race(BaseModel):
    """A stored race."""

    event_id: str
    season: int
    round: int
    name: str
    circuit: str
    session_id: str
    first_utc: datetime | None
    last_utc: datetime | None


class Entry(BaseModel):
    """A car in a race."""

    driver_id: str
    code: str | None
    name: str
    team_id: str
    team: str
    car_number: int


class RaceDetail(Race):
    """A stored race with its entries."""

    entries: list[Entry]


class RunInfo(BaseModel):
    """A run and how it stands. ``label`` is that of its data."""

    run_id: UUID
    session_id: str
    mode: str
    state: RunState | Literal["starting"]
    label: DataLabel
    started_at: datetime
    finished_at: datetime | None
    request: dict[str, Any] | None
    faults: str | None
    error: str | None
    can_be_controlled: bool


class Board(BaseModel):
    """What a run looks like now; ``board`` is ``None`` while it is loading."""

    run: RunInfo
    built_at: datetime | None
    behind_s: float | None
    board: dict[str, Any] | None


class DataQuality(BaseModel):
    """What was wrong with the data of a run, and its counts."""

    problems: list[dict[str, Any]]
    open_problems: int
    stats: dict[str, Any]


class StartRun(BaseModel):
    """A run to start. There is no ``live`` here: that is for the command line."""

    model_config = ConfigDict(extra="forbid")

    kind: Kind
    event_id: str = Field(pattern=r"^\d{4}-\d{2}$")
    driver_id: str | None = None
    team_id: str | None = None
    from_lap: int = Field(default=1, ge=1, le=100)
    start_lap: int | None = Field(default=None, ge=1, le=100)
    to_lap: int | None = Field(default=None, ge=1, le=100)
    speed: float | None = Field(default=1.0, gt=0, le=1000)
    fault: str = "clean"
    seed: int = Field(default=1, ge=0)


class RunStarted(BaseModel):
    """The identity of a run that is loading."""

    run_id: UUID


class Command(BaseModel):
    """A command for the run going on."""

    model_config = ConfigDict(extra="forbid")

    do: Literal["pause", "resume", "speed", "lap", "what_if", "stop"]
    value: float | int | str | None = None
    wait_s: float = Field(default=30.0, gt=0, le=30)

    @model_validator(mode="after")
    def _fits(self) -> Command:
        if self.do == "lap" and not (isinstance(self.value, int) and self.value >= 0):
            raise ValueError("lap needs a whole number")
        if self.do == "speed" and isinstance(self.value, str):
            raise ValueError("speed needs a number, or nothing for as fast as possible")
        if self.do == "what_if" and not isinstance(self.value, str):
            raise ValueError("what_if needs a plan such as 25:hard,41:soft")
        return self


class CommandDone(BaseModel):
    """What came of a command. ``done`` is false while a calculation is in the way."""

    done: bool
    result: dict[str, Any] | None = None


class Measured(BaseModel):
    """One measured result next to the target set before; ``quote`` is where it says so."""

    milestone: int
    what: str
    target: str
    result: str
    met: bool | None
    source: str
    quote: str


GhostWorld = Literal["hindsight", "as_known_then", "rivals_react", "drawn_neutralisations"]


class GhostRival(BaseModel):
    """Place the next stop against a named rival's next stop (Milestone 31)."""

    model_config = ConfigDict(extra="forbid")

    rival: str
    kind: Literal["undercut", "overcut"] = "undercut"
    laps: int = Field(default=1, ge=1, le=10, description="laps before or after its stop")
    compound: Literal["soft", "medium", "hard"] | None = None


class GhostSafetyCar(BaseModel):
    """Stop if a safety car or VSC starts between two laps (Milestone 31)."""

    model_config = ConfigDict(extra="forbid")

    first: int = Field(ge=1)
    last: int = Field(ge=1)
    compound: Literal["soft", "medium", "hard"]
    extra: bool = Field(default=False, description="an extra stop; else the next one is made")


class GhostTeam(BaseModel):
    """The teammate's stops and an optional team order (Milestone 31)."""

    model_config = ConfigDict(extra="forbid")

    plan: str | None = Field(default=None, description="the teammate's stops; real keeps them")
    order_lap: int | None = Field(default=None, ge=1)
    order_for_mate: bool = False


class NewGhost(BaseModel):
    """A ghost to store: one car's stops replaced from the end of one lap."""

    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(pattern=r"^\d{4}-\d{2}$")
    lap: int = Field(ge=1)
    driver_id: str
    plan: str = Field(
        default="real",
        description="stops after the lap, e.g. 25:hard,41:soft; none stays out; real keeps them",
    )
    world: Literal["hindsight", "as_known_then", "rivals_react", "drawn_neutralisations"] = (
        "hindsight"
    )
    iterations: int = Field(default=1000, ge=1, le=20_000)
    seed: int = 7
    name: str = ""
    calculate: bool = True
    rival: GhostRival | None = None
    safety_car: GhostSafetyCar | None = None
    team: GhostTeam | None = None


class GhostChanges(BaseModel):
    """What a revision changes; anything left out stays as it was."""

    model_config = ConfigDict(extra="forbid")

    plan: str | None = None
    world: (
        Literal["hindsight", "as_known_then", "rivals_react", "drawn_neutralisations"] | None
    ) = None
    iterations: int | None = Field(default=None, ge=1, le=20_000)
    seed: int | None = None
    lap: int | None = Field(default=None, ge=1)
    name: str | None = None
    calculate: bool = True
    rival: GhostRival | None = None
    safety_car: GhostSafetyCar | None = None
    team: GhostTeam | None = None
    clear_interventions: bool = Field(
        default=False, description="drop the rival, safety-car and team parts"
    )


class GhostComparison(BaseModel):
    """Stored ghosts of one moment to compare on the same simulated races."""

    model_config = ConfigDict(extra="forbid")

    scenario_ids: list[UUID] = Field(min_length=2, max_length=4)
    robustness: bool = True


class FollowGhost(BaseModel):
    """A ghost to follow in a run going on: one car makes other stops from now on."""

    model_config = ConfigDict(extra="forbid")

    driver_id: str
    plan: str = Field(description="now:hard, 25:hard,41:soft, or none to stay out")
    name: str = Field(default="", max_length=200)


class GhostCopy(BaseModel):
    """A copy under another name."""

    model_config = ConfigDict(extra="forbid")

    name: str = ""


__all__ = [
    "Board",
    "Command",
    "CommandDone",
    "DataQuality",
    "Entry",
    "FollowGhost",
    "GhostChanges",
    "GhostComparison",
    "GhostCopy",
    "GhostRival",
    "GhostSafetyCar",
    "GhostTeam",
    "Health",
    "Labelled",
    "Measured",
    "NewGhost",
    "Race",
    "RaceDetail",
    "RunInfo",
    "RunStarted",
    "StartRun",
]
