"""Following a race lap by lap: what the ghost gains and loses on the real car."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import polars as pl
import pytest

from apex.ghost.follow import (
    CannotFollowError,
    GhostCar,
    LapFacts,
    advance,
    as_ghost,
    facts_of,
    lap_row,
    places,
    run_on,
    start,
)
from apex.ghost.follower import plan_from
from apex.simulation.engine import GREEN, SC, RaceSetup, Stint, simulate
from apex.simulation.snapshot import CarState, RaceSnapshot
from apex.strategy.optimiser import Optimiser, OptimiserConfig
from tests.unit.strategy.test_pit_window import setup

N = 200
CONFIG = OptimiserConfig(seed=7)
CAR = "d2"


def times(now: RaceSetup) -> dict[str, float]:
    assert now.state is not None
    return dict(zip((c.driver_id for c in now.cars), now.state.race_time_s, strict=True))


def later(
    now: RaceSetup, stopped: dict[str, str], loss: float = 22.0, out: tuple[str, ...] = ()
) -> RaceSetup:
    """The real race a lap on: gaps hold, and a stop costs ``loss`` seconds.

    Cars on their out-lap (``out``) still have one-lap-old tyres after it, as in the lap data.
    """
    state = now.state
    assert state is not None
    pits = [c.driver_id in stopped for c in now.cars]
    new = [p or c.driver_id in out for p, c in zip(pits, now.cars, strict=True)]
    return replace(
        now,
        cars=tuple(
            replace(c, strategy=(Stint(0, stopped.get(c.driver_id, c.strategy[0].compound)),))
            for c in now.cars
        ),
        state=replace(
            state,
            lap=state.lap + 1,
            race_time_s=tuple(t + loss * p for t, p in zip(state.race_time_s, pits, strict=True)),
            tyre_age=tuple(1.0 if p else a + 1 for a, p in zip(state.tyre_age, new, strict=True)),
            stops=tuple(s + p for s, p in zip(state.stops, pits, strict=True)),
        ),
    )


def go(
    ghost: GhostCar,
    now: RaceSetup,
    facts: LapFacts,
    loss: float = 22.0,
    out: tuple[str, ...] = (),
) -> tuple[GhostCar, RaceSetup]:
    after = later(now, dict(facts.stopped), loss, out)
    return advance(ghost, now, CAR, facts, times(after), CONFIG), after


def test_the_same_decisions_leave_the_ghost_on_the_real_car() -> None:
    now = setup(lap=10)
    ghost = start(now, CAR, ((12, "hard"), (20, "medium")), N)
    both = {CAR: "hard", "d4": "hard"}
    laps: list[tuple[dict[str, str], tuple[str, ...]]] = [({}, ()), (both, ()), ({}, tuple(both))]
    for stopped, out in (*laps, ({}, ())):
        ghost, now = go(ghost, now, LapFacts(GREEN, stopped), out=out)
        assert not ghost.shift_s.any()
        assert now.state is not None
        assert (ghost.stops, ghost.compound) == (
            now.state.stops[2],
            now.cars[2].strategy[0].compound,
        )
    baseline = Optimiser(now, CAR, CONFIG).run(((20, "medium"),), N, trace=True)
    followed = run_on(ghost, now, CAR, CONFIG)
    np.testing.assert_array_equal(baseline.position, followed.position)
    np.testing.assert_array_equal(baseline.race_time_by_lap, followed.race_time_by_lap)


def test_a_stop_the_real_car_did_not_make_costs_time() -> None:
    now = setup(lap=10)
    ghost, now = go(start(now, CAR, ((11, "hard"),), N), now, LapFacts())
    assert 10 < np.median(ghost.shift_s) < 35
    assert (ghost.made, ghost.plan, ghost.compound) == (((11, "hard"),), (), "hard")
    row = lap_row(ghost, now, CAR)
    assert row["time_gained_s"] < 0
    assert row["place"] > row["real_place"]


def test_a_slow_real_stop_is_not_charged_to_the_ghost() -> None:
    """The ghost stayed out: what the real stop really cost is the ghost's gain."""
    gains = []
    for loss in (22.0, 42.0):
        now = setup(lap=10)
        ghost, _ = go(start(now, CAR, (), N), now, LapFacts(GREEN, {CAR: "hard"}), loss)
        gains.append(-np.median(ghost.shift_s))
    assert gains[1] - gains[0] == pytest.approx(20.0)


def test_a_set_is_one_lap_old_after_its_out_lap() -> None:
    now = setup(lap=10)
    ghost = start(now, CAR, ((11, "hard"),), N)
    ages = []
    for _ in range(3):
        ghost, now = go(ghost, now, LapFacts())
        ages.append(ghost.tyre_age)
    assert ages == [1.0, 1.0, 2.0]


def test_the_same_stop_gives_the_same_used_set() -> None:
    now = setup(lap=10)
    ghost, now = go(start(now, CAR, ((11, "hard"),), N), now, LapFacts(GREEN, {CAR: "hard"}))
    assert now.state is not None
    ages = tuple(4.0 if c.driver_id == CAR else 9.0 for c in now.cars)
    used = LapFacts(ages={c.driver_id: a for c, a in zip(now.cars, ages, strict=True)})
    ghost, now = go(ghost, now, used)
    assert ghost.tyre_age == 4.0
    now = replace(now, state=replace(now.state, tyre_age=ages))  # type: ignore[type-var]
    ghost, _ = go(ghost, now, LapFacts())
    assert not ghost.shift_s.any()


def test_a_planned_stop_is_brought_forward_when_a_safety_car_comes_out() -> None:
    now = setup(lap=10)
    near, _ = go(start(now, CAR, ((15, "hard"),), N), now, LapFacts(SC))
    assert near.made == ((11, "hard"),)
    assert near.moved == ((15, 11),)
    far, _ = go(start(now, CAR, ((25, "hard"),), N), now, LapFacts(SC))
    assert far.made == ()
    assert now.state is not None
    out_already = replace(now, state=replace(now.state, neutral=SC, neutral_laps=1))
    known, _ = go(start(out_already, CAR, ((15, "hard"),), N), out_already, LapFacts(SC))
    assert known.made == (), "it was known when the plan was made"


def test_the_ghost_races_from_its_own_place_and_tyres() -> None:
    now = setup(lap=10)
    ghost = replace(start(now, CAR, (), N), shift_s=np.full(N, 100.0), compound="hard")
    shifted = as_ghost(now, CAR, ghost)
    assert shifted.start_shift_s is not None
    assert shifted.cars[2].strategy[0].compound == "hard"
    assert (places(ghost, now, CAR) == len(now.cars)).all()
    assert run_on(ghost, now, CAR, CONFIG).position[:, 2].mean() > 5


def test_a_starting_shift_of_zero_changes_no_number() -> None:
    now = setup(lap=10)
    plain = simulate(now, N)
    shifted = simulate(replace(now, start_shift_s=np.zeros((N, len(now.cars)))), N)
    np.testing.assert_array_equal(plain.finish_time_s, shifted.finish_time_s)
    with pytest.raises(ValueError, match="per simulated race"):
        simulate(replace(now, start_shift_s=np.zeros((N + 1, len(now.cars)))), N)


def _after(status: str = "green") -> RaceSnapshot:
    cars = (CarState("d0", 1, 0.0, False, 0, "hard", 1.0, 1, None, True),)
    return RaceSnapshot("2025-01-R", "test", 11, 30, status, 35.0, cars)


def _rows(compound: str = "medium", worst: str | None = "vsc") -> pl.DataFrame:
    return pl.DataFrame(
        {"lap": [11], "compound": [compound], "label_track_status_worst": [worst]},
        schema_overrides={"label_track_status_worst": pl.String},
    )


def test_facts_of_a_lap() -> None:
    facts = facts_of(_rows(), 11, 30, _after())
    assert (facts.status, dict(facts.stopped)) == (2, {"d0": "hard"})
    assert facts.ages == {"d0": 1.0}
    with pytest.raises(CannotFollowError, match="red flag"):
        facts_of(_rows(worst="red"), 11, 30, _after())
    with pytest.raises(CannotFollowError, match="red flag"):
        facts_of(_rows(worst=None), 11, 30, _after("red"))
    with pytest.raises(CannotFollowError, match="wet"):
        facts_of(_rows("intermediate"), 11, 30, _after())


def test_now_means_the_end_of_the_next_lap() -> None:
    assert plan_from("now:hard,30:soft", 20) == ((21, "hard"), (30, "soft"))
    assert plan_from("none", 20) == ()
    with pytest.raises(ValueError, match="now"):
        plan_from("now", 20)
