"""Ghost scenarios: the decision asked about, its world, and the checks it must pass.

A scenario replaces one car's stops after the branch lap with a plan. A plan lists the
remaining stops as ``(in-lap, compound)``; an empty plan stays out to the flag. That covers
pitting now (the next lap), on a later lap, staying out, moving or adding a stop and
choosing each compound.

Scenarios are never changed: a revision is a new scenario that names its parent.

Format 2 (Milestone 31) adds interventions: a stop placed against a named rival, a stop that
depends on a safety car or VSC, and the teammate's stops with an optional team order. It also
separates how rivals stop from how neutralisations come (:data:`WORLD_SETTINGS`).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from typing import Any

from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.optimiser import COMPOUNDS, MAX_STINT, PLAN_LENGTH

Plan = tuple[tuple[int, str], ...]
SCENARIO_VERSION = 2
MAX_STOPS = PLAN_LENGTH - 1
"""Further stops the simulator keeps room for (the current stint takes one place)."""

HINDSIGHT = "hindsight"
"""Everything but the car asked about is real: rivals' stops, neutralisations, retirements."""
AS_KNOWN_THEN = "as_known_then"
"""Only what was known at the branch point: rivals follow the stop policy, safety cars and
retirements are drawn."""
RIVALS_REACT = "rivals_react"
"""Rivals follow the stop policy; safety cars, VSCs and retirements are the real ones."""
DRAWN_NEUTRALISATIONS = "drawn_neutralisations"
"""Rivals make their real stops; safety cars, VSCs and retirements are drawn."""
WORLDS = (HINDSIGHT, AS_KNOWN_THEN, RIVALS_REACT, DRAWN_NEUTRALISATIONS)
REAL, POLICY, DRAWN = "real", "policy", "drawn"
WORLD_SETTINGS = {
    HINDSIGHT: (REAL, REAL),
    AS_KNOWN_THEN: (POLICY, DRAWN),
    RIVALS_REACT: (POLICY, REAL),
    DRAWN_NEUTRALISATIONS: (REAL, DRAWN),
}
"""World name: (how rivals stop, how safety cars, VSCs and retirements come)."""


def world_of(rivals: str, neutralisations: str) -> str:
    """The world with these two settings."""
    for name, settings in WORLD_SETTINGS.items():
        if settings == (rivals, neutralisations):
            return name
    raise ValueError(f"no world with rivals {rivals!r} and neutralisations {neutralisations!r}")


UNDERCUT, OVERCUT = "undercut", "overcut"
MAX_RIVAL_LAPS = 10
ORDER_COST_S = 0.5
"""Assumed time a car loses letting its teammate by (no data: an explicit assumption)."""
ORDER_WITHIN_S = 1.0
"""A team order applies only when the car letting by is at most this far ahead."""


@dataclass(frozen=True)
class RivalMove:
    """Stop ``laps`` laps before (undercut) or after (overcut) a named rival's next stop.

    The ghost's next stop moves there; its later stops stay. ``compound`` is the tyre fitted
    (``None``: that of the car's next real stop, or the other dry compound if it has none).
    """

    rival: str
    kind: str = UNDERCUT
    compound: str | None = None
    laps: int = 1

    def __post_init__(self) -> None:
        """Check the kind, distance and tyre."""
        if self.kind not in (UNDERCUT, OVERCUT):
            raise ValueError(f"a rival move is {UNDERCUT} or {OVERCUT}, not {self.kind!r}")
        if not 1 <= self.laps <= MAX_RIVAL_LAPS:
            raise ValueError(f"stop 1 to {MAX_RIVAL_LAPS} laps before or after the rival")
        if self.compound is not None and self.compound not in COMPOUNDS:
            raise ValueError(f"{self.compound!r} is not a dry compound")


@dataclass(frozen=True)
class NeutralStop:
    """Stop if a safety car or VSC starts between laps ``first`` and ``last``.

    ``extra``: an extra stop, the planned ones stay; otherwise the next planned stop is
    made then (and nothing happens without one).
    """

    first: int
    last: int
    compound: str
    extra: bool = False

    def __post_init__(self) -> None:
        """Check the window and tyre."""
        if not 1 <= self.first <= self.last:
            raise ValueError("a safety-car window runs from one lap to the same or a later lap")
        if self.compound not in COMPOUNDS:
            raise ValueError(f"{self.compound!r} is not a dry compound")


@dataclass(frozen=True)
class TeamMove:
    """The teammate's stops after the branch lap, and optionally a team order.

    ``plan`` ``None`` keeps the teammate's real stops. A team order from ``order_lap`` on
    lets the car asked about by its teammate (``order_for_mate``: the other way round).
    """

    plan: Plan | None = None
    order_lap: int | None = None
    order_for_mate: bool = False


@dataclass(frozen=True)
class Interventions:
    """Everything a scenario changes besides the car's own plan."""

    rival: RivalMove | None = None
    neutral: NeutralStop | None = None
    team: TeamMove | None = None

    def empty(self) -> bool:
        """True when nothing is set."""
        return self.rival is None and self.neutral is None and self.team is None

    def to_json(self) -> dict[str, Any]:
        """As stored (``strategy.ghost_scenario.interventions``)."""
        out = asdict(self)
        team = out.get("team")
        if team and team["plan"] is not None:
            team["plan"] = [list(stop) for stop in team["plan"]]
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> Interventions:
        """From :meth:`to_json`."""
        if not data:
            return cls()
        rival, neutral, team = data.get("rival"), data.get("neutral"), data.get("team")
        mate = None
        if team:
            plan = team.get("plan")
            mate = TeamMove(
                None if plan is None else tuple((int(lap), str(c)) for lap, c in plan),
                team.get("order_lap"),
                bool(team.get("order_for_mate", False)),
            )
        return cls(
            RivalMove(**rival) if rival else None,
            NeutralStop(**neutral) if neutral else None,
            mate,
        )


DEFAULT_ITERATIONS = 1000
MAX_ITERATIONS = 20_000
MEMORY_LIMIT_MB = 1500
"""Working memory one ghost may need on top of its race."""
BYTES_PER_CAR_LAP = 130.0
"""Measured for the largest ghost (three simulations): about 125 bytes per simulated race,
car and lap (Milestone 32)."""
DEFAULT_SEED = 7


def parse_plan(text: str) -> Plan:
    """``25:hard,41:soft``; ``none`` (or empty) stays out to the flag.

    Raises:
        ValueError: when the text is not a plan.
    """
    if text.strip().lower() in ("", "none"):
        return ()
    out = []
    for part in text.split(","):
        lap, _, compound = part.strip().lower().partition(":")
        if not lap.isdigit() or compound not in COMPOUNDS:
            raise ValueError(f"not a stop: {part!r} (use LAP:COMPOUND, e.g. 25:hard)")
        out.append((int(lap), compound))
    return tuple(out)


REAL_PLAN = "real"
"""Plan text standing for the car's real stops after the branch lap."""


def parse_window(text: str) -> tuple[int, int]:
    """``20-30`` (or ``25``): the laps a safety-car stop may fire on.

    Raises:
        ValueError: when the text is not a window.
    """
    first, _, last = text.strip().partition("-")
    last = last or first
    if not (first.strip().isdigit() and last.strip().isdigit()):
        raise ValueError(f"not a lap window: {text!r} (e.g. 20-30)")
    return int(first), int(last)


def interventions_from(
    rival: str | None = None,
    kind: str = UNDERCUT,
    laps: int = 1,
    rival_compound: str | None = None,
    sc_window: str | None = None,
    sc_compound: str | None = None,
    sc_extra: bool = False,
    mate_plan: str | None = None,
    order_lap: int | None = None,
    order_for_mate: bool = False,
) -> Interventions:
    """Interventions from the plain values a command line or form gives.

    ``mate_plan`` ``real`` (or ``None`` with a team order) keeps the teammate's real stops.

    Raises:
        ValueError: when a value is wrong.
    """
    move = None if not rival else RivalMove(rival, kind, rival_compound or None, laps)
    neutral = None
    if sc_window:
        if not sc_compound:
            raise ValueError("a safety-car stop needs the tyre to fit")
        first, last = parse_window(sc_window)
        neutral = NeutralStop(first, last, sc_compound, sc_extra)
    team = None
    if mate_plan is not None or order_lap is not None:
        plan = None
        if mate_plan is not None and mate_plan.strip().lower() != REAL_PLAN:
            plan = parse_plan(mate_plan)
        team = TeamMove(plan, order_lap, order_for_mate)
    return Interventions(move, neutral, team)


def plan_text(plan: Plan) -> str:
    """The plan as ``25:hard,41:soft``, or ``none``."""
    return ",".join(f"{lap}:{compound}" for lap, compound in plan) or "none"


@dataclass(frozen=True)
class Scenario:
    """One ghost: a car, a branch point, a plan and how it is simulated.

    Attributes:
        event_id: The race, e.g. ``2024-01``.
        lap: Branch point: the end of this lap (the leader's laps completed).
        driver_id: The car whose stops change.
        plan: Its stops after ``lap``.
        world: :data:`HINDSIGHT` or :data:`AS_KNOWN_THEN`.
        iterations: Simulated races per timeline.
        seed: Random seed; Baseline and Ghost share every draw.
        name: The user's name for it.
        parent_id: The scenario this one revises or copies, if any.
    """

    event_id: str
    lap: int
    driver_id: str
    plan: Plan
    world: str = HINDSIGHT
    iterations: int = DEFAULT_ITERATIONS
    seed: int = DEFAULT_SEED
    name: str = ""
    parent_id: str | None = None
    version: int = field(default=SCENARIO_VERSION)
    interventions: Interventions = field(default_factory=Interventions)

    def __post_init__(self) -> None:
        """Check what can be checked without the race."""
        if self.world not in WORLDS:
            raise ValueError(f"unknown world {self.world!r}; one of {', '.join(WORLDS)}")
        if not 1 <= self.iterations <= MAX_ITERATIONS:
            raise ValueError(f"iterations must be between 1 and {MAX_ITERATIONS}")
        if self.lap < 1:
            raise ValueError("the branch point must be the end of lap 1 or later")
        if len(self.event_id) != 7 or self.event_id[4] != "-":
            raise ValueError(f"not an event id: {self.event_id!r} (e.g. 2024-01)")
        if self.interventions.rival is not None and self.plan:
            raise ValueError("a move against a rival makes the plan: give no plan with it")
        if (
            self.interventions.rival is not None
            and self.interventions.rival.rival == self.driver_id
        ):
            raise ValueError("the rival must be another car")

    @property
    def session_id(self) -> str:
        """The race session."""
        return f"{self.event_id}-R"

    def definition(self) -> dict[str, Any]:
        """Everything that decides the result (JSON)."""
        out = asdict(self)
        out["plan"] = [list(stop) for stop in self.plan]
        out.pop("name")
        out.pop("parent_id")
        out.pop("interventions")
        if not self.interventions.empty():  # format 1 scenarios keep their fingerprint
            out["interventions"] = self.interventions.to_json()
        return out

    def sha256(self) -> str:
        """Fingerprint of :meth:`definition`."""
        text = json.dumps(self.definition(), sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Checked:
    """A plan that can be simulated, with what the user should know about it."""

    plan: Plan
    warnings: tuple[str, ...]
    assumptions: tuple[str, ...]


def check_plan(plan: Sequence[tuple[int, str]], snapshot: RaceSnapshot, driver_id: str) -> Checked:
    """Refuse a plan that cannot be driven from the branch point; warn about the rest.

    Raises:
        ValueError: with the reason.
        LookupError: when the car is not running.
    """
    car = snapshot.car(driver_id)
    plan = tuple((int(lap), str(c)) for lap, c in plan)
    if car.in_pit:
        raise ValueError(
            f"{driver_id} is in the pit lane at the end of lap {snapshot.lap}: branch a lap later"
        )
    if len(plan) > MAX_STOPS:
        raise ValueError(f"at most {MAX_STOPS} further stops are simulated")
    first, last = snapshot.lap + 1, snapshot.total_laps - 1
    for lap, compound in plan:
        if compound not in COMPOUNDS:
            raise ValueError(f"{compound!r} is not a dry compound: {', '.join(COMPOUNDS)}")
        if not first <= lap <= last:
            raise ValueError(f"stops must be on laps {first} to {last}")
    if any(b <= a for (a, _), (b, _) in pairwise(plan)):
        raise ValueError("stops must be in order, on different laps")
    warnings = []
    fitted = {car.compound, *(c for _, c in plan)}
    if not car.compound_rule_met and len((fitted | set(car.used)) & set(COMPOUNDS)) < 2:
        warnings.append(
            "breaks the two-compound rule: the car would be disqualified (simulated as if not)"
        )
    if any(note.startswith(f"{driver_id}:") for note in snapshot.notes):
        warnings.extend(n for n in snapshot.notes if n.startswith(f"{driver_id}:"))
    # Laps on each set: the current one has done ``tyre_age - 1`` already; a set fitted at
    # the end of in-lap ``a`` runs from lap ``a + 1`` to the next in-lap or the flag.
    starts = [(snapshot.lap - (car.tyre_age - 1), car.compound), *plan]
    ends = [lap for lap, _ in plan] + [snapshot.total_laps]
    for (start, compound), end in zip(starts, ends, strict=True):
        length = round(end - start)
        if length > MAX_STINT[compound]:
            warnings.append(
                f"{compound} tyres {length} laps old by the end of their stint: more than the"
                f" {MAX_STINT[compound]} laps the tyre model is trusted for, so their pace is"
                " uncertain"
            )
    assumptions = (
        "tyre sets left are not known: every compound is assumed available, new",
        "a stop is made at the end of its in-lap; pit-lane time is drawn as for any stop",
    )
    return Checked(plan, tuple(warnings), assumptions)


def check_size(iterations: int, cars: int, laps: int) -> None:
    """Refuse a ghost that needs more memory than :data:`MEMORY_LIMIT_MB`.

    Raises:
        ValueError: with the number of simulated races that fits.
    """
    fits = int(MEMORY_LIMIT_MB * 1e6 / (BYTES_PER_CAR_LAP * cars * laps))
    if iterations > fits:
        raise ValueError(
            f"{iterations} simulated races need more than {MEMORY_LIMIT_MB} MB of memory for"
            f" {cars} cars over {laps} laps: at most {fits // 100 * 100} fit"
        )


__all__ = [
    "AS_KNOWN_THEN",
    "DEFAULT_ITERATIONS",
    "DEFAULT_SEED",
    "DRAWN",
    "DRAWN_NEUTRALISATIONS",
    "HINDSIGHT",
    "MAX_ITERATIONS",
    "MAX_STOPS",
    "MEMORY_LIMIT_MB",
    "ORDER_COST_S",
    "ORDER_WITHIN_S",
    "OVERCUT",
    "POLICY",
    "REAL",
    "REAL_PLAN",
    "RIVALS_REACT",
    "SCENARIO_VERSION",
    "UNDERCUT",
    "WORLDS",
    "WORLD_SETTINGS",
    "Checked",
    "Interventions",
    "NeutralStop",
    "Plan",
    "RivalMove",
    "Scenario",
    "TeamMove",
    "check_plan",
    "check_size",
    "interventions_from",
    "parse_plan",
    "parse_window",
    "plan_text",
    "world_of",
]
