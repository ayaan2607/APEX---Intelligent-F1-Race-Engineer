"""Ghost scenarios: the decision asked about, its world, and the checks it must pass.

A scenario replaces one car's stops after the branch lap with a plan. A plan lists the
remaining stops as ``(in-lap, compound)``; an empty plan stays out to the flag. That covers
pitting now (the next lap), on a later lap, staying out, moving or adding a stop and
choosing each compound.

Scenarios are never changed: a revision is a new scenario that names its parent.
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
SCENARIO_VERSION = 1
MAX_STOPS = PLAN_LENGTH - 1
"""Further stops the simulator keeps room for (the current stint takes one place)."""

HINDSIGHT = "hindsight"
"""Everything but the car asked about is real: rivals' stops, neutralisations, retirements."""
AS_KNOWN_THEN = "as_known_then"
"""Only what was known at the branch point: rivals follow the stop policy, safety cars and
retirements are drawn."""
WORLDS = (HINDSIGHT, AS_KNOWN_THEN)

DEFAULT_ITERATIONS = 1000
MAX_ITERATIONS = 20_000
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


__all__ = [
    "AS_KNOWN_THEN",
    "DEFAULT_ITERATIONS",
    "DEFAULT_SEED",
    "HINDSIGHT",
    "MAX_ITERATIONS",
    "MAX_STOPS",
    "SCENARIO_VERSION",
    "WORLDS",
    "Checked",
    "Plan",
    "Scenario",
    "check_plan",
    "parse_plan",
    "plan_text",
]
