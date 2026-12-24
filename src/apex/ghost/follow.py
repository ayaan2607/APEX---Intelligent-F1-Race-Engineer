"""A ghost that follows a race while it goes on (decision Q11).

The ghost car took another decision at the end of one lap. From then on the race goes on
around it: rivals, safety cars and VSCs are the real ones up to now. Lap by lap,
:func:`advance` simulates one lap from the real race state twice, with the same random
numbers: once for the real car and once for the ghost, which sits where its own laps have
brought it. What is kept is how far the ghost is from the real car, in each simulated race.

The ghost is never put back to the real car's position or tyres. Two rules decide its time at
the end of a lap:

* Usually it is the real car's time plus the simulated difference: whatever the lap really
  cost, both paid.
* On a lap on which the real car stopped and the ghost did not, and the lap after it (its time
  then still settles), the real lap says nothing about the ghost. Its simulated lap is used,
  placed among the rivals by their real times.

From the latest lap on, :func:`run_on` simulates both cars to the flag as advice does.
Rivals do not react to the ghost on laps already run: they made their real stops.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

import numpy as np
import polars as pl

from apex.ghost.scenario import DEFAULT_ITERATIONS, Plan
from apex.models.tyre_data import DRY_COMPOUNDS
from apex.simulation.engine import GREEN, RaceSetup, SimulationResult, Stint, simulate
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features
from apex.strategy.decision_eval import neutral_schedule
from apex.strategy.optimiser import Optimiser, OptimiserConfig

NEVER = 100_000
"""In-lap of a stop that is not made: keeps every car's plan, and so the draws, one length."""
MIN_RIVALS = 3
"""Rivals needed to place a simulated lap in the real race."""


@dataclass(frozen=True)
class LapFacts:
    """What really happened on one lap.

    Attributes:
        status: ``GREEN``, ``SC`` or ``VSC``.
        stopped: Tyre fitted by every car that stopped at its end.
        ages: Age of every car's set at the end of the lap. A used set shows only once its
            out-lap has ended.
    """

    status: int = GREEN
    stopped: Mapping[str, str] = field(default_factory=dict)
    ages: Mapping[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class GhostCar:
    """The ghost at the end of :attr:`lap`.

    Attributes:
        shift_s: Behind the real car in each simulated race (negative: ahead).
        compound, tyre_age, stops, used: As in :class:`~apex.simulation.snapshot.CarState`.
        plan: Stops still to be made.
        made: Stops made since the ghost started.
        neutral: A safety car or VSC that came out since the start is still out.
        settling: The real car stopped on this lap and the ghost did not.
        moved: Stops brought forward under a safety car or VSC: planned lap, lap made.
    """

    lap: int
    shift_s: np.ndarray
    compound: str
    tyre_age: float
    stops: int
    rule_met: bool
    plan: Plan
    made: Plan = ()
    neutral: bool = False
    settling: bool = False
    moved: tuple[tuple[int, int], ...] = ()


def start(
    setup: RaceSetup, driver_id: str, plan: Plan, iterations: int = DEFAULT_ITERATIONS
) -> GhostCar:
    """The ghost where it leaves the real car: the same car with another plan.

    Raises:
        ValueError: when the setup does not start mid-race.
        LookupError: when the car is not running.
    """
    k, state = _index(setup, driver_id), setup.state
    if state is None:
        raise ValueError("a ghost starts from a mid-race state")
    return GhostCar(
        lap=state.lap,
        shift_s=np.zeros(iterations),
        compound=setup.cars[k].strategy[0].compound,
        tyre_age=float(state.tyre_age[k]),
        stops=int(state.stops[k]),
        rule_met=setup.cars[k].second_compound,
        plan=plan,
    )


def _index(setup: RaceSetup, driver_id: str) -> int:
    for k, car in enumerate(setup.cars):
        if car.driver_id == driver_id:
            return k
    raise LookupError(f"{driver_id} is not running")


def as_ghost(setup: RaceSetup, driver_id: str, ghost: GhostCar) -> RaceSetup:
    """``setup`` with the ghost in place of the real car.

    Raises:
        ValueError: when they are not at the same lap.
    """
    k, state = _index(setup, driver_id), setup.state
    if state is None or state.lap != ghost.lap:
        raise ValueError(f"the ghost is at the end of lap {ghost.lap}, the race is not")
    shift = np.zeros((ghost.shift_s.size, len(setup.cars)))
    shift[:, k] = ghost.shift_s
    ages, stops, cars = list(state.tyre_age), list(state.stops), list(setup.cars)
    ages[k], stops[k] = ghost.tyre_age, ghost.stops
    cars[k] = replace(
        cars[k],
        strategy=(Stint(0, ghost.compound),),
        second_compound=ghost.rule_met,
    )
    return replace(
        setup,
        cars=tuple(cars),
        state=replace(state, tyre_age=tuple(ages), stops=tuple(stops)),
        start_shift_s=shift,
    )


def _one_lap(
    setup: RaceSetup, status: int, stopped: Mapping[str, str], iterations: int, seed: int
) -> np.ndarray:
    """Race times ``[iteration, car]`` one lap on, with every stop and the status known."""
    assert setup.state is not None
    lap = setup.state.lap + 1
    cars = tuple(
        replace(
            car,
            strategy=(
                car.strategy[0],
                Stint(lap, stopped[car.driver_id])
                if car.driver_id in stopped
                else Stint(NEVER, car.strategy[0].compound),
            ),
            policy=False,
            reacts=False,
            retire_lap=None,
            neutral_rule=None,
        )
        for car in setup.cars
    )
    one = replace(
        setup,
        cars=cars,
        laps=lap,
        retire_per_lap=0.0,
        sc_pit_window=0,
        stop_sd_laps=0.0,
        stop_curve=None,
        neutral_schedule=(*[GREEN] * lap, status),
    )
    return simulate(one, iterations, seed + lap).finish_time_s


def advance(
    ghost: GhostCar,
    setup: RaceSetup,
    driver_id: str,
    facts: LapFacts,
    after: Mapping[str, float],
    config: OptimiserConfig,
    own_laps: bool = False,
) -> GhostCar:
    """The ghost one lap later.

    Args:
        ghost: The ghost at the end of a lap.
        setup: The real race at that moment.
        driver_id: The car.
        facts: What happened on the next lap.
        after: Real race times at its end, by driver (the same zero for all).
        config: Seed, and how close a planned stop is brought forward.
        own_laps: Never use the real car's laps (to test the simulated ones).

    Raises:
        LookupError: when the car has no time at the end of the lap.
    """
    if driver_id not in after:
        raise LookupError(f"{driver_id} has no time at the end of lap {ghost.lap + 1}")
    k, lap = _index(setup, driver_id), ghost.lap + 1
    was_neutral = setup.state is not None and setup.state.neutral != GREEN
    neutral = facts.status != GREEN and (ghost.neutral or not was_neutral)
    plan, moved = ghost.plan, ghost.moved
    due = bool(plan) and plan[0][0] <= lap
    if plan and not due and neutral and plan[0][0] - lap <= config.reaction_laps:
        moved, due = (*moved, (plan[0][0], lap)), True
    tyre = plan[0][1] if due else None

    n = ghost.shift_s.size
    others = {d: c for d, c in facts.stopped.items() if d != driver_id}
    mine = others if tyre is None else {**others, driver_id: tyre}
    settling = driver_id in facts.stopped and tyre is None
    same = tyre == facts.stopped.get(driver_id) and not own_laps and _is_real(ghost, setup, k)
    if same:
        shift = ghost.shift_s  # the same car, the same lap: both simulations would be one
    else:
        ghosts = _one_lap(as_ghost(setup, driver_id, ghost), facts.status, mine, n, config.seed)
        placed = None
        if settling or ghost.settling or own_laps:
            placed = _among_rivals(setup, ghosts, k, facts, after)
        if placed is None:
            real = _one_lap(setup, facts.status, facts.stopped, n, config.seed)
            placed = ghosts[:, k] - real[:, k]
        shift = placed
    # After its out-lap a set is one lap old, whatever the simulator counts on that lap.
    if tyre is not None:
        age = setup.new_set_age
    else:
        out_lap = bool(ghost.made and ghost.made[-1][0] == ghost.lap)
        age = 1.0 if out_lap else ghost.tyre_age + 1.0
    if same:  # it is the real car, so it has the real car's set, used or new
        age = facts.ages.get(driver_id, age)
    return GhostCar(
        lap=lap,
        shift_s=shift,
        compound=ghost.compound if tyre is None else tyre,
        tyre_age=age,
        stops=ghost.stops + (tyre is not None),
        rule_met=ghost.rule_met or (tyre is not None and tyre != ghost.compound),
        plan=plan[1:] if due else plan,
        made=ghost.made if tyre is None else (*ghost.made, (lap, tyre)),
        neutral=neutral,
        settling=settling,
        moved=moved,
    )


def _is_real(ghost: GhostCar, setup: RaceSetup, k: int) -> bool:
    """Whether the ghost still is the real car: same place, same tyres."""
    assert setup.state is not None
    return (
        not ghost.shift_s.any()
        and ghost.compound == setup.cars[k].strategy[0].compound
        and ghost.tyre_age == setup.state.tyre_age[k]
        and ghost.stops == setup.state.stops[k]
    )


def _among_rivals(
    setup: RaceSetup, ghosts: np.ndarray, k: int, facts: LapFacts, after: Mapping[str, float]
) -> np.ndarray | None:
    """The ghost's simulated lap placed by the rivals' real times (``None``: too few)."""
    rivals = [
        i
        for i, car in enumerate(setup.cars)
        if i != k
        and car.driver_id not in facts.stopped
        and np.isfinite(after.get(car.driver_id, np.inf))
    ]
    if len(rivals) < MIN_RIVALS:
        return None
    real = np.array([after[setup.cars[i].driver_id] for i in rivals])
    zero = np.median(real[None, :] - ghosts[:, rivals], axis=1)
    return np.asarray(ghosts[:, k] + zero - after[setup.cars[k].driver_id], dtype=np.float64)


def places(ghost: GhostCar, setup: RaceSetup, driver_id: str) -> np.ndarray:
    """The ghost's place among the real rivals in each simulated race."""
    assert setup.state is not None
    k = _index(setup, driver_id)
    times = np.asarray(setup.state.race_time_s, dtype=float)
    mine = times[k] + ghost.shift_s
    rivals = np.delete(times, k)
    return np.asarray(1 + (rivals[None, :] < mine[:, None]).sum(axis=1), dtype=np.int64)


def run_on(
    ghost: GhostCar,
    setup: RaceSetup,
    driver_id: str,
    config: OptimiserConfig,
    trace: bool = True,
) -> SimulationResult:
    """The ghost's race from now to the flag; Baseline's is :meth:`Optimiser.run`."""
    optimiser = Optimiser(as_ghost(setup, driver_id, ghost), driver_id, config)
    return optimiser.run(ghost.plan, ghost.shift_s.size, trace=trace)


class CannotFollowError(Exception):
    """The race can no longer be followed; the message says why."""


def snapshot_after(table: pl.DataFrame, lap: int, total_laps: int) -> RaceSnapshot:
    """The race at the end of a lap that is over, with the tyres since seen on each car.

    Raises:
        LookupError: when the table has no such lap.
    """
    seen = table.filter((pl.col("lap") == lap + 2) & pl.col("compound").is_in(list(DRY_COMPOUNDS)))
    fitted = {str(d): str(c) for d, c in seen.select("driver_id", "compound").iter_rows()}
    return snapshot_from_features(table, lap, total_laps, fitted)


def facts_of(table: pl.DataFrame, lap: int, total_laps: int, after: RaceSnapshot) -> LapFacts:
    """What happened on ``lap``; ``after`` is the race at its end.

    Raises:
        CannotFollowError: a red flag or wet-weather tyres, which the simulator does not cover.
    """
    rows = table.filter(pl.col("lap") == lap)
    if rows["compound"].is_in(["intermediate", "wet"]).any():
        raise CannotFollowError(f"cars on wet-weather tyres on lap {lap}: dry races only")
    if after.track_status == "red" or (rows["label_track_status_worst"] == "red").any():
        raise CannotFollowError(f"red flag on lap {lap}: a free tyre change is not modelled")
    return LapFacts(
        neutral_schedule(rows, total_laps)[lap],
        {c.driver_id: c.compound for c in after.cars if c.in_pit},
        {c.driver_id: c.tyre_age for c in after.cars},
    )


def lap_row(ghost: GhostCar, setup: RaceSetup, driver_id: str) -> dict[str, float]:
    """One followed lap, for showing: time gained on the real car, and both places."""
    assert setup.state is not None
    times = np.asarray(setup.state.race_time_s, dtype=float)
    low, middle, high = (float(q) for q in np.quantile(-ghost.shift_s, (0.1, 0.5, 0.9)))
    return {
        "lap": ghost.lap,
        "time_gained_s": round(middle, 3) + 0.0,
        "gained_p10": round(low, 3) + 0.0,
        "gained_p90": round(high, 3) + 0.0,
        "place": float(np.median(places(ghost, setup, driver_id))),
        "real_place": 1 + int((times < times[_index(setup, driver_id)]).sum()),
    }


__all__ = [
    "CannotFollowError",
    "GhostCar",
    "LapFacts",
    "advance",
    "as_ghost",
    "facts_of",
    "lap_row",
    "places",
    "run_on",
    "snapshot_after",
    "start",
]
