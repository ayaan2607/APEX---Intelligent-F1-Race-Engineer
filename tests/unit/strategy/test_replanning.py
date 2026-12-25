"""The replay in which our car decides again when a safety car comes out."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import polars as pl
import pytest

from apex.simulation.engine import SC, VSC, RaceSetup, simulate
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.optimiser import Plan
from apex.strategy.replanning import (
    LAST_LAPS,
    new_neutral_laps,
    play,
    strategy,
)
from tests.unit.simulation.test_engine import LAPS
from tests.unit.simulation.test_stop_policy_engine import mid

DRIVER = "d2"
PLAN: Plan = ((26, "hard"),)


def world(*neutral: tuple[int, int]) -> RaceSetup:
    schedule = [0] * (LAPS + 1)
    for lap, status in neutral:
        schedule[lap] = status
    setup = replace(mid(), neutral_schedule=tuple(schedule), retire_per_lap=0.0)
    cars = tuple(
        replace(c, driver_id=f"d{i}", reacts=False, pace_sd_pct=0.0)
        for i, c in enumerate(setup.cars)
    )
    return replace(setup, cars=cars)


def rows() -> pl.DataFrame:
    """The real race: our car stopped for softs on lap 11, which its replay does not do."""
    return pl.DataFrame(
        [
            {
                "session_id": "2025-05-R",
                "circuit_id": "jeddah",
                "lap": lap,
                "driver_id": f"d{i}",
                "order_at_line": i + 1,
                "laps_down_at_line": 0,
                "gap_to_leader_at_line_ms": None if i == 0 else 9_000 * i,
                "interval_to_ahead_at_line_ms": None if i == 0 else 9_000,
                "compound": "soft" if i == 2 and lap > 11 else "medium",
                "tyre_age_laps": lap - 11 if i == 2 and lap > 11 else lap,
                "pit_stops": int(i == 2 and lap > 11),
                "recent_median_lap_ms": 92_000,
                "track_status": "green",
                "track_temp_c": 40.0,
            }
            for lap in range(2, LAPS + 1)
            for i in range(6)
        ]
    )


class Recorder:
    """A judge that notes what it is shown and answers with a fixed plan, or keeps the old."""

    def __init__(self, answer: Plan | None = None) -> None:
        self.answer = answer
        self.seen: list[tuple[RaceSnapshot, Plan]] = []

    def __call__(self, snapshot: RaceSnapshot, plan: Plan) -> Plan:
        self.seen.append((snapshot, plan))
        return plan if self.answer is None else self.answer


def driven(setup: RaceSetup, judge: Recorder, plan: Plan = PLAN) -> tuple[np.ndarray, Plan]:
    out = play(setup, rows(), DRIVER, plan, frozenset({"medium"}), judge, 40, 7)
    return out.position, out.plan


def fixed(setup: RaceSetup, plan: Plan) -> np.ndarray:
    cars = list(setup.cars)
    cars[2] = replace(cars[2], strategy=strategy(cars[2].strategy[0], plan))
    return simulate(replace(setup, cars=tuple(cars)), 40, 7).position[:, 2]


def test_only_a_new_neutralisation_asks_for_a_decision() -> None:
    schedule = [0] * (LAPS + 1)
    schedule[10] = schedule[11] = SC  # in progress at the start
    schedule[15] = schedule[16] = SC
    schedule[20] = VSC
    schedule[LAPS - LAST_LAPS + 1] = SC  # too late
    assert new_neutral_laps(tuple(schedule), 10, LAPS) == [15, 20]


def test_without_a_neutralisation_the_plan_is_driven_as_it_is() -> None:
    judge = Recorder()
    position, plan = driven(world(), judge)
    assert not judge.seen
    assert plan == PLAN
    np.testing.assert_array_equal(position, fixed(world(), PLAN))


def test_a_kept_plan_gives_the_fixed_replay_and_a_new_one_replaces_the_rest() -> None:
    setup = world((20, SC), (21, SC))
    np.testing.assert_array_equal(driven(setup, Recorder())[0], fixed(setup, PLAN))
    early: Plan = ((20, "hard"),)
    position, plan = driven(setup, Recorder(early))
    assert plan == early
    np.testing.assert_array_equal(position, fixed(setup, early))


def test_the_judge_sees_the_replay_and_not_what_our_car_really_did() -> None:
    judge = Recorder()
    driven(world((20, SC), (21, SC)), judge)
    ((snapshot, ahead),) = judge.seen
    car = snapshot.car(DRIVER)
    assert snapshot.lap == 19
    assert snapshot.track_status == "safety_car"
    assert ahead == PLAN
    assert (car.compound, car.stops, car.used) == ("medium", 0, ("medium",))
    assert car.tyre_age == pytest.approx(20.0)
    assert [c.position for c in snapshot.cars] == list(range(1, 7))
    assert snapshot.cars[0].race_time_s == 0.0
    # Rivals are where the replay has them, not where the rows say.
    assert snapshot.cars[1].race_time_s < 9.0


def test_stops_already_made_stay_and_count() -> None:
    judge = Recorder(())
    _, plan = driven(world((20, VSC)), judge, ((14, "hard"), (23, "soft")))
    ((snapshot, ahead),) = judge.seen
    assert snapshot.track_status == "vsc"
    assert ahead == ((23, "soft"),)
    assert plan == ((14, "hard"),)
    car = snapshot.car(DRIVER)
    assert (car.compound, car.stops, car.used) == ("hard", 1, ("hard", "medium"))


def test_every_neutralisation_gets_its_own_decision() -> None:
    judge = Recorder()
    driven(world((16, SC), (24, VSC)), judge)
    assert [s.lap for s, _ in judge.seen] == [15, 23]
