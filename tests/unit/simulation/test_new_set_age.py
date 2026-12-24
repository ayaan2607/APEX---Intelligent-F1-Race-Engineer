"""How old a newly fitted set is: laps already done on it, as in the lap data."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from apex.simulation.engine import Stint, simulate
from tests.unit.strategy.test_pit_window import setup

N = 50


def test_a_new_set_has_done_no_lap_on_its_out_lap() -> None:
    now = setup(lap=10)
    cars = list(now.cars)
    cars[2] = replace(cars[2], strategy=(Stint(0, "medium"), Stint(14, "hard")))
    ages = {}
    for new in (0.0, 1.0):
        done = simulate(replace(now, cars=tuple(cars), new_set_age=new), N, trace=True)
        assert done.tyre_age_by_lap is not None
        ages[new] = done.tyre_age_by_lap[0, 2, 13:17].tolist()
    assert now.state is not None
    before = now.state.tyre_age[2] + 3
    assert ages[0.0] == [before, 0.0, 1.0, 2.0]
    assert ages[1.0] == [before, 1.0, 2.0, 3.0]


def test_without_a_stop_nothing_changes() -> None:
    now = setup(lap=10)
    now = replace(now, cars=tuple(replace(c, strategy=(Stint(0, "medium"),)) for c in now.cars))
    old, new = (simulate(replace(now, new_set_age=a), N) for a in (1.0, 0.0))
    np.testing.assert_array_equal(old.finish_time_s, new.finish_time_s)


def test_every_later_lap_is_one_lap_of_wear_faster() -> None:
    now = setup(lap=10)
    assert now.tyre_table is not None
    alone = replace(
        now,
        cars=(replace(now.cars[0], strategy=(Stint(0, "medium"), Stint(12, "hard"))),),
        state=replace(
            now.state,  # type: ignore[type-var]
            race_time_s=(0.0,),
            tyre_age=(10.0,),
            stops=(0,),
        ),
    )
    old, new = (simulate(replace(alone, new_set_age=a), 1, deterministic=True) for a in (1.0, 0.0))
    laps = now.laps - 12
    curve = now.tyre_table["hard"]
    gained = curve[laps] - curve[0]
    assert old.finish_time_s[0, 0] - new.finish_time_s[0, 0] == pytest.approx(gained)
