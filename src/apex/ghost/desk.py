"""Creating, revising, copying and calculating stored ghosts (shared by CLI and API).

A stored race is read once and kept for the next ghosts of the same race. Nothing here
writes anything but new rows of ``strategy.ghost_scenario`` and ``strategy.ghost_result``;
the race's own data are only read.
"""

from __future__ import annotations

import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from apex.ghost.compare import check_comparable, compare
from apex.ghost.interventions import check_interventions
from apex.ghost.run import simulate_ghost
from apex.ghost.scenario import (
    REAL_PLAN,
    Interventions,
    Plan,
    Scenario,
    check_plan,
    check_size,
    parse_plan,
    plan_text,
)
from apex.ghost.world import Race, World, build_world, load_race, real_plan, snapshot_at
from apex.simulation.snapshot import RaceSnapshot
from apex.storage.repositories import ghosts

RACES_KEPT = 2
Log = Callable[[str], None]


def scenario_of(row: dict[str, Any]) -> Scenario:
    """The scenario stored in ``row``.

    Raises:
        ValueError: for a ghost that followed a run: only its run can calculate it.
    """
    if row.get("run_id") is not None:
        raise ValueError(f"this ghost followed run {row['run_id']}; it belongs to that run")
    return Scenario(
        event_id=str(row["session_id"])[:7],
        lap=int(row["branch_lap"]),
        driver_id=str(row["driver_id"]),
        plan=tuple((int(lap), str(c)) for lap, c in row["plan"]),
        world=str(row["world"]),
        iterations=int(row["iterations"]),
        seed=int(row["seed"]),
        name=str(row["name"]),
        parent_id=None if row["parent_id"] is None else str(row["parent_id"]),
        version=int(row["scenario_version"]),
        interventions=Interventions.from_json(row.get("interventions")),
    )


def default_name(scenario: Scenario) -> str:
    """A name saying what the scenario changes."""
    parts = []
    move = scenario.interventions.rival
    if move is not None:
        side = "before" if move.kind == "undercut" else "after"
        parts.append(f"{move.kind} {move.rival} ({move.laps} lap{'s' * (move.laps > 1)} {side})")
    else:
        parts.append(plan_text(scenario.plan))
    rule = scenario.interventions.neutral
    if rule is not None:
        what = "extra stop" if rule.extra else "stop early"
        parts.append(f"{what} for {rule.compound} if neutralised on laps {rule.first}-{rule.last}")
    team = scenario.interventions.team
    if team is not None:
        if team.plan is not None:
            parts.append(f"teammate {plan_text(team.plan)}")
        if team.order_lap is not None:
            parts.append(f"team order from lap {team.order_lap}")
    return f"{scenario.driver_id} from lap {scenario.lap}: " + "; ".join(parts)


def snapshot_json(snapshot: RaceSnapshot) -> dict[str, Any]:
    """The race state branched from, as stored."""
    out = asdict(snapshot)
    out["cutoff_utc"] = None if snapshot.cutoff_utc is None else snapshot.cutoff_utc.isoformat()
    return out


@dataclass
class GhostDesk:
    """Ghosts of stored races.

    Args:
        engine: The database.
        data_dir: The data root (feature store, models).
        now: The clock.
        code_version: Recorded with each result.
    """

    engine: Engine
    data_dir: Path
    now: Callable[[], datetime]
    code_version: str
    log: Log = print
    _races: OrderedDict[str, Race] = field(default_factory=OrderedDict)

    def race(self, event_id: str) -> Race:
        """A stored race, read once.

        Raises:
            LookupError: when it has no data.
        """
        if event_id in self._races:
            self._races.move_to_end(event_id)
            return self._races[event_id]
        race = load_race(self.engine, self.data_dir, event_id, self.log)
        self._races[event_id] = race
        while len(self._races) > RACES_KEPT:
            self._races.popitem(last=False)
        return race

    def branch(self, event_id: str, lap: int) -> dict[str, Any]:
        """The race at the end of ``lap``: every car with what is known of it, for choosing.

        Raises:
            ValueError, LookupError: when the moment is not covered.
        """
        race = self.race(event_id)
        snapshot = snapshot_at(race, lap)
        cars = []
        for car in snapshot.cars:
            ahead = next((c for c in snapshot.cars if c.position == car.position - 1), None)
            behind = next((c for c in snapshot.cars if c.position == car.position + 1), None)
            cars.append(
                {
                    "driver_id": car.driver_id,
                    "team_id": self._team(race, car.driver_id),
                    "position": car.position,
                    "gap_to_leader_s": round(car.race_time_s, 3),
                    "gap_estimated": car.estimated_time,
                    "gap_ahead_s": None
                    if ahead is None
                    else round(car.race_time_s - ahead.race_time_s, 3),
                    "gap_behind_s": None
                    if behind is None
                    else round(behind.race_time_s - car.race_time_s, 3),
                    "compound": car.compound,
                    "tyre_age": car.tyre_age,
                    "stops": car.stops,
                    "used": list(car.used),
                    "in_pit": car.in_pit,
                    "real_plan": plan_text(real_plan(race, snapshot, car.driver_id)),
                }
            )
        return {
            "event_id": event_id,
            "lap": lap,
            "total_laps": race.total_laps,
            "track_status": snapshot.track_status,
            "cutoff_utc": None if snapshot.cutoff_utc is None else snapshot.cutoff_utc.isoformat(),
            "cars": cars,
            "notes": list(snapshot.notes),
        }

    @staticmethod
    def _team(race: Race, driver_id: str) -> str | None:
        teams = race.rows.filter(race.rows["driver_id"] == driver_id)["team_id"]
        return None if teams.is_empty() else str(teams[0])

    def plan_of(self, event_id: str, lap: int, driver_id: str, text: str) -> Plan:
        """``text`` as a plan; ``real`` is the car's real stops after ``lap``.

        Raises:
            ValueError, LookupError: when the text or the moment is wrong.
        """
        if text.strip().lower() != REAL_PLAN:
            return parse_plan(text)
        race = self.race(event_id)
        return real_plan(race, snapshot_at(race, lap, driver_id), driver_id)

    def compare(self, scenario_ids: list[uuid.UUID], robust: bool = True) -> dict[str, Any]:
        """Stored ghosts of one moment side by side (not stored).

        Raises:
            LookupError, ValueError: when they cannot be compared.
        """
        stored = [self.stored(i) for i in scenario_ids]
        scenarios = [scenario_of(row) for row in stored]
        check_comparable(scenarios)
        out = compare(self.world(scenarios[0]), scenarios, robust)
        for plan, row in zip(out["plans"], stored, strict=True):
            plan["ghost_scenario_id"] = str(row["ghost_scenario_id"])
        return out

    def world(self, scenario: Scenario) -> World:
        """The world of ``scenario``.

        Raises:
            ValueError, LookupError: when its moment is not covered.
        """
        return build_world(
            self.race(scenario.event_id), scenario.lap, scenario.driver_id, scenario.world
        )

    def create(self, scenario: Scenario, plan_text: str | None = None) -> dict[str, Any]:
        """Check ``scenario`` against its race and store it (not yet calculated).

        ``plan_text`` (``real`` included) replaces the scenario's plan, unless a rival move
        makes the plan.

        Raises:
            ValueError, LookupError: when it cannot be simulated.
        """
        if plan_text is not None and scenario.interventions.rival is None:
            plan = self.plan_of(scenario.event_id, scenario.lap, scenario.driver_id, plan_text)
            scenario = replace(scenario, plan=plan)
        world = self.world(scenario)
        checked = check_plan(scenario.plan, world.snapshot, scenario.driver_id)
        check_size(scenario.iterations, len(world.setup.cars), world.setup.laps)
        check_interventions(world, scenario)
        scenario = replace(scenario, plan=checked.plan)
        name = scenario.name.strip() or default_name(scenario)
        values = {
            "parent_id": None if scenario.parent_id is None else uuid.UUID(scenario.parent_id),
            "session_id": scenario.session_id,
            "driver_id": scenario.driver_id,
            "branch_lap": scenario.lap,
            "world": scenario.world,
            "plan": [list(stop) for stop in scenario.plan],
            "interventions": scenario.interventions.to_json(),
            "iterations": scenario.iterations,
            "seed": scenario.seed,
            "name": name,
            "scenario_version": scenario.version,
            "definition_sha256": scenario.sha256(),
        }
        scenario_id = ghosts.add_scenario(self.engine, values, self.now())
        stored = ghosts.scenario(self.engine, scenario_id)
        assert stored is not None
        return {**stored, "warnings": list(checked.warnings)}

    def stored(self, scenario_id: uuid.UUID) -> dict[str, Any]:
        """A stored scenario.

        Raises:
            LookupError: when there is none.
        """
        row = ghosts.scenario(self.engine, scenario_id)
        if row is None:
            raise LookupError(f"no ghost scenario {scenario_id}")
        return row

    def revise(self, scenario_id: uuid.UUID, **changes: Any) -> dict[str, Any]:
        """A new scenario from a stored one, with ``changes``; the old one stays as it is.

        Raises:
            LookupError, ValueError: as :meth:`create`.
        """
        old = scenario_of(self.stored(scenario_id))
        if isinstance(changes.get("plan"), str):
            changes["plan"] = self.plan_of(
                old.event_id,
                int(changes.get("lap", old.lap)),
                str(changes.get("driver_id", old.driver_id)),
                changes["plan"],
            )
        moved = changes.get("interventions", old.interventions).rival is not None
        if moved:
            if changes.get("plan"):
                raise ValueError("a move against a rival makes the plan: give no plan with it")
            changes["plan"] = ()
        allowed = {
            "plan",
            "world",
            "iterations",
            "seed",
            "name",
            "lap",
            "driver_id",
            "interventions",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"cannot change {', '.join(sorted(unknown))}")
        if "name" not in changes:
            changes["name"] = ""
        new = replace(old, **changes, parent_id=str(scenario_id))
        return self.create(new)

    def duplicate(self, scenario_id: uuid.UUID, name: str = "") -> dict[str, Any]:
        """A copy of a stored scenario under another name."""
        old = self.stored(scenario_id)
        return self.revise(scenario_id, name=name or f"{old['name']} (copy)")

    def calculate(self, scenario_id: uuid.UUID) -> dict[str, Any]:
        """Simulate a stored scenario and store the result.

        Raises:
            LookupError, ValueError: when it can no longer be simulated.
        """
        scenario = scenario_of(self.stored(scenario_id))
        started = time.perf_counter()
        world = self.world(scenario)
        run = simulate_ghost(world, scenario)
        seconds = time.perf_counter() - started
        result_id = ghosts.add_result(
            self.engine,
            scenario_id,
            snapshot_json(world.snapshot),
            run.result,
            self.code_version,
            seconds,
            self.now(),
        )
        found = ghosts.results(self.engine, scenario_id)
        return next(r for r in found if r["ghost_result_id"] == result_id)


__all__ = ["RACES_KEPT", "GhostDesk", "default_name", "scenario_of", "snapshot_json"]
