"""Interventions beyond the car's own plan (Milestone 31).

* A move against a named rival places the car's next stop a number of laps before (undercut)
  or after (overcut) the rival's next stop. Where rivals make their real stops, that is the
  real stop; where they follow the stop policy, it is the lap on which the rival most often
  makes its next stop in Baseline (the same seed, so the same simulated races).
* The rival's reply to an undercut is weighted as in the pit-window module (Milestone 13):
  P(cover) from the registered rival-response model, the rival stopping on the next lap,
  against the rival stopping on its own lap. One lap before, the two are the same stop, so
  there is nothing to weight.
* A stop that depends on a safety car or VSC becomes the car's
  :class:`~apex.simulation.engine.NeutralRule`.
* The teammate's stops replace its own (or its policy), with the double-stack loss of the
  shared pit box, and an optional team order (:class:`~apex.simulation.engine.TeamOrder`)
  whose cost is an assumption.

Nothing here changes the world when no intervention is set.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import polars as pl

from apex.ghost.scenario import (
    ORDER_COST_S,
    ORDER_WITHIN_S,
    POLICY,
    UNDERCUT,
    WORLD_SETTINGS,
    Plan,
    RivalMove,
    Scenario,
    check_plan,
    plan_text,
)
from apex.ghost.world import World, real_plan
from apex.models.response import ResponseModel
from apex.simulation.engine import NeutralRule, RaceSetup, SimulationResult, Stint, TeamOrder
from apex.strategy.optimiser import COMPOUNDS
from apex.strategy.pit_window import NEVER
from apex.strategy.team import with_teams

SC_STOP_WARNING = (
    "stops under a safety car are costed from earlier seasons' stops, which were too dear at"
    " some races (Barcelona 2025): a stop under a neutralisation may look worse than it is"
)


@dataclass(frozen=True)
class RivalStop:
    """The rival's next stop as the ghost sees it."""

    lap: int
    compound: str
    source: str
    """``real`` or ``predicted`` (the most common lap in Baseline)."""
    share: float = 1.0
    """Share of Baseline's simulated races in which it stops after the branch lap."""


def padded(setup: RaceSetup, stints: list[Stint]) -> tuple[Stint, ...]:
    """``stints`` padded to the longest strategy in ``setup`` (keeps every draw in place)."""
    length = max(len(c.strategy) for c in setup.cars)
    pad = [Stint(NEVER + i, stints[-1].compound) for i in range(length - len(stints))]
    return tuple(stints + pad)


def fixed(setup: RaceSetup, driver_id: str, plan: Plan) -> RaceSetup:
    """``driver_id`` makes exactly the stops of ``plan`` from its current stint."""
    cars = []
    for car in setup.cars:
        if car.driver_id == driver_id:
            stints = [car.strategy[0], *(Stint(lap, c) for lap, c in plan)]
            car = replace(car, strategy=padded(setup, stints), policy=False)
        cars.append(car)
    return replace(setup, cars=tuple(cars))


def index_of(setup: RaceSetup, driver_id: str) -> int:
    """The car's place in the setup.

    Raises:
        LookupError: when it is not running.
    """
    for i, car in enumerate(setup.cars):
        if car.driver_id == driver_id:
            return i
    raise LookupError(f"{driver_id} is not running")


def rival_stop(world: World, rival: str, base: SimulationResult) -> RivalStop | None:
    """The rival's next stop after the branch lap (``None``: it makes none)."""
    rivals, _ = WORLD_SETTINGS[world.kind]
    lap = world.snapshot.lap
    if rivals != POLICY:
        plan = real_plan(world.race, world.snapshot, rival)
        return RivalStop(plan[0][0], plan[0][1], "real") if plan else None
    stops, fitted = base.stops_by_lap, base.compound_by_lap
    if stops is None or fitted is None:
        raise ValueError("Baseline was run without a trace")
    r = base.drivers.index(rival)
    made = stops[:, r, lap:].astype(int) - int(stops[0, r, lap])
    stopped = made.max(axis=1) > 0
    if stopped.mean() < 0.5:
        return None
    first = lap + np.argmax(made > 0, axis=1)[stopped]
    common = Counter(first.tolist()).most_common(1)[0][0]
    tyres = fitted[stopped, r, first]
    tyre = Counter(tyres.tolist()).most_common(1)[0][0]
    return RivalStop(int(common), base.compounds[int(tyre)], "predicted", float(stopped.mean()))


def moved_plan(world: World, move: RivalMove, stop: RivalStop) -> Plan:
    """The car's plan with its next stop ``laps`` before or after the rival's.

    Raises:
        ValueError: when that lap is already past or too late.
    """
    now, total, laps = world.snapshot.lap, world.race.total_laps, move.laps
    lap = stop.lap - laps if move.kind == UNDERCUT else stop.lap + laps
    if lap <= now:
        raise ValueError(
            f"{move.rival} stops on lap {stop.lap}: {laps} lap(s) before it is already past"
        )
    if lap >= total:
        raise ValueError(f"{move.rival} stops on lap {stop.lap}: too late to stop after it")
    base = world.baseline
    car = world.snapshot.car(world.driver_id)
    compound = move.compound or (
        base[0][1] if base else next(c for c in ("hard", "medium") if c != car.compound)
    )
    later = tuple(s for s in base[1:] if s[0] > lap + 1)
    return ((lap, compound), *later)


def rival_reply_plan(world: World, rival: str, stop: RivalStop, lap: int) -> Plan:
    """The rival's stops when it covers on ``lap``: its next stop moved there."""
    rivals, _ = WORLD_SETTINGS[world.kind]
    later: Plan = ()
    if rivals != POLICY:
        plan = real_plan(world.race, world.snapshot, rival)
        later = tuple(s for s in plan[1:] if s[0] > lap + 1)
    return ((lap, stop.compound), *later)


def response_probability(
    model: ResponseModel | None, world: World, rival: str, lap: int
) -> float | None:
    """P(the rival covers when the car stops on ``lap``), as the pit-window module asks it."""
    if model is None:
        return None
    snap = world.snapshot
    me, them = snap.car(world.driver_id), snap.car(rival)
    ahead = lap - snap.lap - 1
    row = pl.DataFrame(
        {
            "gap_s": [float(me.race_time_s - them.race_time_s)],
            "defender_age": [float(them.tyre_age + ahead)],
            "attacker_age": [float(me.tyre_age + ahead)],
            "laps_left_fraction": [(world.race.total_laps - lap) / world.race.total_laps],
            "defender_compound": [them.compound],
            "defender_stops": [int(them.stops)],
        }
    )
    return float(model.predict(row)[0])


def ahead_of(result: SimulationResult, k: int, r: int, lap: int) -> dict[str, Any]:
    """P(car ``k`` ahead of car ``r`` at the end of ``lap``) and the gap (negative = ahead)."""
    times = result.race_time_by_lap
    if times is None:
        raise ValueError("the simulation was run without a trace")
    mine, theirs = times[:, k, lap], times[:, r, lap]
    both = np.isfinite(mine) & np.isfinite(theirs)
    if not both.any():
        return {"lap": lap, "p_ahead": None, "gap_s_median": None, "races": 0}
    gap = mine[both] - theirs[both]
    return {
        "lap": lap,
        "p_ahead": round(float(np.mean(gap < 0)), 4),
        "gap_s_median": round(float(np.median(gap)), 3),
        "races": int(both.sum()),
    }


def ahead_once_stopped(result: SimulationResult, k: int, r: int, branch: int) -> dict[str, Any]:
    """P(car ``k`` ahead of car ``r`` once both have made their next stop), race by race.

    In each simulated race the comparison is at the end of the lap after the later of the two
    cars' next stops after ``branch`` (the flag if either makes none), so a rival whose drawn
    stop is late is not counted ahead merely for not having stopped yet.
    """
    times, stops = result.race_time_by_lap, result.stops_by_lap
    if times is None or stops is None:
        raise ValueError("the simulation was run without a trace")
    last = times.shape[2] - 1
    made = stops[:, (k, r), branch:].astype(int) - stops[:, (k, r), branch : branch + 1]
    stopped = made.max(axis=2) > 0
    first = branch + np.argmax(made > 0, axis=2)
    lap = np.where(stopped.all(axis=1), np.minimum(first.max(axis=1) + 1, last), last)
    rows = np.arange(times.shape[0])
    mine, theirs = times[rows, k, lap], times[rows, r, lap]
    both = np.isfinite(mine) & np.isfinite(theirs)
    if not both.any():
        return {
            "p_ahead": None,
            "gap_s_median": None,
            "gap_s_sd": None,
            "races": 0,
            "rival_stopped": None,
        }
    gap = mine[both] - theirs[both]
    return {
        "p_ahead": round(float(np.mean(gap < 0)), 4),
        "gap_s_median": round(float(np.median(gap)), 3),
        "gap_s_sd": round(float(gap.std()), 3),
        "races": int(both.sum()),
        "rival_stopped": round(float(stopped[:, 1].mean()), 4),
        "lap_median": int(np.median(lap)),
    }


def finish_ahead(result: SimulationResult, k: int, r: int) -> float:
    """P(car ``k`` is classified ahead of car ``r``)."""
    return round(float(np.mean(result.position[:, k] < result.position[:, r])), 4)


def with_rule(setup: RaceSetup, driver_id: str, scenario: Scenario) -> RaceSetup:
    """The car with the scenario's safety-car stop, if it has one."""
    rule = scenario.interventions.neutral
    if rule is None:
        return setup
    cars = tuple(
        replace(c, neutral_rule=NeutralRule(rule.first, rule.last, rule.compound, rule.extra))
        if c.driver_id == driver_id
        else c
        for c in setup.cars
    )
    return replace(setup, cars=cars)


def rule_summary(result: SimulationResult, k: int, scenario: Scenario) -> dict[str, Any] | None:
    """How often, and on which laps, the safety-car stop fired."""
    rule = scenario.interventions.neutral
    if rule is None:
        return None
    fired = result.rule_lap
    laps = fired[:, k] if fired is not None else np.full(result.position.shape[0], -1)
    hit = laps >= 0
    counts = Counter(laps[hit].tolist())
    return {
        "first": rule.first,
        "last": rule.last,
        "compound": rule.compound,
        "extra": rule.extra,
        "p_fired": round(float(hit.mean()), 4),
        "laps": {str(lap): round(n / laps.size, 4) for lap, n in sorted(counts.items())},
    }


@dataclass(frozen=True)
class TeamSetups:
    """Baseline's and the ghost's setups with the teammate's stops and any team order."""

    mate: str
    base: RaceSetup
    ghost: RaceSetup
    mate_plan: Plan
    real_mate_plan: Plan
    warnings: tuple[str, ...]
    assumptions: tuple[str, ...]


def team_setups(world: World, scenario: Scenario, setup: RaceSetup) -> TeamSetups | None:
    """The team part of the scenario, from ``setup`` (``None``: no team part).

    Raises:
        ValueError: when the car has no teammate running or the teammate's plan is wrong.
    """
    move = scenario.interventions.team
    if move is None:
        return None
    mate = world.race.teammate(world.driver_id)
    if mate is None or mate not in [c.driver_id for c in setup.cars]:
        raise ValueError(f"{world.driver_id} has no teammate running at the branch point")
    snap = world.snapshot
    teams = world.race.teams()
    base = with_teams(setup, teams, world.race.double_stop_s)
    real = real_plan(world.race, snap, mate)
    warnings: list[str] = []
    assumptions = [
        f"teammates stopping on the same lap: the second car loses what is missing of"
        f" {world.race.double_stop_s:.1f} s between pit exits"
    ]
    ghost = base
    mate_plan = real
    if move.plan is not None:
        checked = check_plan(move.plan, snap, mate)
        mate_plan = checked.plan
        warnings += [f"{mate}: {w}" for w in checked.warnings]
        ghost = fixed(base, mate, mate_plan)
    if move.order_lap is not None:
        if not snap.lap < move.order_lap < world.race.total_laps:
            raise ValueError("a team order must come after the branch lap and before the flag")
        me = world.driver_id
        driver, let_by = (mate, me) if move.order_for_mate else (me, mate)
        order = TeamOrder(move.order_lap, driver, let_by, ORDER_COST_S, ORDER_WITHIN_S)
        ghost = replace(ghost, team_orders=(order,))
        assumptions.append(
            f"team order from lap {move.order_lap}: {let_by} lets {driver} by once, if directly"
            f" ahead by at most {ORDER_WITHIN_S:.1f} s on a green lap, and loses an assumed"
            f" {ORDER_COST_S:.1f} s (no data on what a team order costs)"
        )
    return TeamSetups(mate, base, ghost, mate_plan, real, tuple(warnings), tuple(assumptions))


def check_interventions(world: World, scenario: Scenario) -> None:
    """What can be checked before simulating.

    Raises:
        ValueError, LookupError: when an intervention cannot be applied at this moment.
    """
    rule = scenario.interventions.neutral
    if rule is not None:
        if rule.first <= world.snapshot.lap:
            raise ValueError(f"the safety-car window must start after lap {world.snapshot.lap}")
        if rule.last >= world.race.total_laps:
            raise ValueError(f"the safety-car window must end before lap {world.race.total_laps}")
    move = scenario.interventions.rival
    if move is not None:
        world.snapshot.car(move.rival)
    team_setups(world, scenario, world.setup)


def plan_or_none(plan: Plan | None) -> str | None:
    """Plan text, or ``None``."""
    return None if plan is None else plan_text(plan)


__all__ = [
    "COMPOUNDS",
    "SC_STOP_WARNING",
    "RivalStop",
    "TeamSetups",
    "ahead_of",
    "ahead_once_stopped",
    "check_interventions",
    "finish_ahead",
    "fixed",
    "index_of",
    "moved_plan",
    "padded",
    "plan_or_none",
    "response_probability",
    "rival_reply_plan",
    "rival_stop",
    "rule_summary",
    "team_setups",
    "with_rule",
]
