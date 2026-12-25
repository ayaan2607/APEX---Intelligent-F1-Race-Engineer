"""A replay in which our car may react to a safety car (evaluation only, decision X12).

The replay world of :mod:`apex.strategy.decision_eval` drives an advised plan to the flag
whatever happens. A real car does not: most cars that use a safety car stop on the very lap
it comes out. Here a planner decides again for our car on each lap on which a safety car or
VSC comes out, from the state the replay has reached. The same planner decides whichever
plan is being judged. Rivals keep their real stops.

The decision is taken with the race at the end of the lap before and the knowledge that the
track is neutral. A car that had already passed the pit entry could not have used that; the
data used here does not say so, and it holds for all compared plans alike.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np
import polars as pl

from apex.simulation.engine import GREEN, SC, RaceSetup, SimulationResult, Stint, simulate
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features
from apex.strategy.optimiser import Plan

Judge = Callable[[RaceSnapshot, Plan], Plan]
"""Gives the plan to drive from a snapshot on, given the plan driven so far."""
STATUS = {True: "safety_car", False: "vsc"}
LAST_LAPS = 6
"""No new decision on the last laps, as in ``decision_laps``."""
NEVER = 10_000
LENGTH = 9
"""Common length of all strategies, so that equal laps have equal draws."""


@dataclass(frozen=True)
class Played:
    """One plan driven to the flag.

    Attributes:
        position: Our car's place in each simulated run.
        plan: The stops really made or still planned at the flag.
        changes: ``(lap, before, after)`` for each new decision.
    """

    position: np.ndarray
    plan: Plan
    changes: tuple[tuple[int, Plan, Plan], ...]


def new_neutral_laps(schedule: tuple[int, ...], lap: int, total_laps: int) -> list[int]:
    """Laps after ``lap`` on which a safety car or VSC comes out."""
    return [
        x
        for x in range(max(lap + 1, 2), total_laps - LAST_LAPS + 1)
        if schedule[x] != GREEN and schedule[x - 1] == GREEN
    ]


def neutral_snapshot(rows: pl.DataFrame, lap: int, total_laps: int, status: int) -> RaceSnapshot:
    """The race at the end of ``lap`` once it is known that the next lap is neutral."""
    snapshot = snapshot_from_features(rows, lap, total_laps)
    return replace(snapshot, track_status=STATUS[status == SC], sc_laps=0, neutral_first=True)


def replayed_snapshot(
    snapshot: RaceSnapshot, result: SimulationResult, driver: str
) -> RaceSnapshot:
    """``snapshot`` with the replay's times for all cars and our car's tyres and stops.

    Rivals stop as they really did, so their tyres stay those of ``snapshot``. A stop on
    the lap just completed is fully paid in the replay's times: no car is still in the pits.

    Raises:
        LookupError: when our car is not running there.
    """
    lap = snapshot.lap
    if (
        result.race_time_by_lap is None
        or result.tyre_age_by_lap is None
        or result.compound_by_lap is None
        or result.stops_by_lap is None
    ):
        raise ValueError("the replay needs a trace")
    times = np.median(result.race_time_by_lap[:, :, lap], axis=0)
    index = {d: i for i, d in enumerate(result.drivers)}
    running = [
        c for c in snapshot.cars if c.driver_id in index and np.isfinite(times[index[c.driver_id]])
    ]
    if driver not in {c.driver_id for c in running}:
        raise LookupError(f"{driver} is not running at lap {lap} of the replay")
    running.sort(key=lambda c: float(times[index[c.driver_id]]))
    leader = float(times[index[running[0].driver_id]])
    k = index[driver]
    cars = []
    ahead: float | None = None
    for position, car in enumerate(running, start=1):
        time = float(times[index[car.driver_id]]) - leader
        moved = replace(
            car,
            position=position,
            race_time_s=time,
            estimated_time=False,
            interval_s=None if ahead is None else time - ahead,
            in_pit=False,
        )
        if car.driver_id == driver:
            fitted = result.compounds[_usual(result.compound_by_lap[:, k, lap])]
            before = {c for c in car.used if c not in ("soft", "medium", "hard")}
            moved = replace(
                moved,
                compound=fitted,
                tyre_age=float(np.median(result.tyre_age_by_lap[:, k, lap])),
                stops=_usual(result.stops_by_lap[:, k, lap]),
                used=tuple(sorted(before | {fitted})),
            )
        cars.append(moved)
        ahead = time
    return replace(snapshot, cars=tuple(cars))


def _usual(values: np.ndarray) -> int:
    seen, counts = np.unique(values, return_counts=True)
    return int(seen[np.argmax(counts)])


def strategy(current: Stint, plan: Plan) -> tuple[Stint, ...]:
    """The car's stints for ``plan``, padded to :data:`LENGTH`."""
    stints = (current, *(Stint(lap, c) for lap, c in plan))
    if len(stints) >= LENGTH:
        raise ValueError(f"a plan of {len(plan)} stops is too long")
    pad = (Stint(NEVER + i, stints[-1].compound) for i in range(LENGTH - len(stints)))
    return (*stints, *pad)


def play(
    world: RaceSetup,
    rows: pl.DataFrame,
    driver: str,
    plan: Plan,
    used: frozenset[str],
    judge: Judge,
    iterations: int,
    seed: int,
) -> Played:
    """Drive ``plan`` in ``world``, deciding again on each lap a safety car or VSC comes out.

    Args:
        world: The replay world (:func:`apex.strategy.decision_eval.replay_setup`).
        rows: Feature rows of the race.
        driver: Our car.
        plan: The plan to judge, from the end of the world's lap.
        used: Compounds our car has used up to then, the fitted one included.
        judge: Decides again. It keeps a plan by returning it.
        iterations: Runs of the replay.
        seed: Of its random draws.
    """
    if world.state is None or world.neutral_schedule is None:
        raise ValueError("a replay world has a state and the real neutralisations")
    schedule = world.neutral_schedule
    k = [c.driver_id for c in world.cars].index(driver)
    current = world.cars[k].strategy[0]

    def drive(stops: Plan, trace: bool) -> SimulationResult:
        cars = list(world.cars)
        # The planner has the say on every new neutralisation; nothing else moves a stop.
        cars[k] = replace(cars[k], strategy=strategy(current, stops), reacts=False)
        return simulate(replace(world, cars=tuple(cars)), iterations, seed, trace=trace)

    changes = []
    for lap in new_neutral_laps(schedule, world.state.lap, world.laps):
        done = tuple(s for s in plan if s[0] < lap)
        ahead = tuple(s for s in plan if s[0] >= lap)
        seen = replayed_snapshot(
            neutral_snapshot(rows, lap - 1, world.laps, schedule[lap]), drive(plan, True), driver
        )
        fitted = used | {c for _, c in done}
        seen = replace(
            seen,
            cars=tuple(
                replace(c, used=tuple(sorted(fitted | set(c.used))))
                if c.driver_id == driver
                else c
                for c in seen.cars
            ),
        )
        chosen = judge(seen, ahead)
        if chosen != ahead:
            changes.append((lap, ahead, chosen))
        plan = done + chosen
    return Played(drive(plan, False).position[:, k], plan, tuple(changes))


__all__ = [
    "Judge",
    "Played",
    "neutral_snapshot",
    "new_neutral_laps",
    "play",
    "replayed_snapshot",
    "strategy",
]
