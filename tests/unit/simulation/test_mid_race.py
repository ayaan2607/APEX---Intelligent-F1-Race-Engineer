"""Engine from a mid-race state: state checks, tyre table, trace and pit-lane blocking."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from apex.simulation.engine import RaceState, Stint, simulate
from tests.unit.simulation.test_engine import race

STATE = RaceState(
    lap=10,
    race_time_s=(0.0, 1.0, 2.0, 3.0, 4.0, 5.0),
    tyre_age=(11.0,) * 6,
    stops=(0,) * 6,
)


def test_mid_race_run_starts_from_the_state() -> None:
    setup = replace(race(), state=STATE)
    result = simulate(setup, iterations=40, seed=1, trace=True)
    trace = result.race_time_by_lap
    assert trace is not None
    assert trace.shape == (40, 6, setup.laps + 1)
    np.testing.assert_allclose(trace[:, :, 10], np.tile(STATE.race_time_s, (40, 1)))
    assert np.isnan(trace[:, :, :10]).all()
    assert (result.laps_completed[np.isfinite(result.finish_time_s)] == setup.laps).all()
    # The one planned stop (lap 15) is made by every car still running then.
    assert set(np.unique(result.stops)) <= {0, 1}
    assert result.stops.mean() > 0.9


def test_trace_is_off_by_default() -> None:
    assert simulate(replace(race(), state=STATE), iterations=5).race_time_by_lap is None


def test_state_is_checked() -> None:
    with pytest.raises(ValueError, match="one entry per car"):
        simulate(replace(race(), state=replace(STATE, stops=(0,))), iterations=2)
    with pytest.raises(ValueError, match="outside"):
        simulate(replace(race(), state=replace(STATE, lap=race().laps)), iterations=2)
    early = race(strategy=(Stint(0, "medium"), Stint(8, "hard")))
    with pytest.raises(ValueError, match="after lap 10"):
        simulate(replace(early, state=STATE), iterations=2)


def test_deterministic_mid_race_keeps_order_of_equal_cars() -> None:
    setup = replace(race(pace=(0.0,) * 6), state=STATE)
    result = simulate(setup, deterministic=True)
    assert list(result.position[0]) == [1, 2, 3, 4, 5, 6]


def test_tyre_table_replaces_the_linear_wear() -> None:
    flat: dict[str, tuple[float, ...]] = {"medium": (0.0,) * 40, "hard": (0.0,) * 40}
    steep: dict[str, tuple[float, ...]] = {
        "medium": tuple(0.5 * a for a in range(40)),
        "hard": (0.0,) * 40,
    }
    base = replace(race(strategy=(Stint(0, "medium"),)), state=STATE)
    slow = simulate(replace(base, tyre_table=steep), deterministic=True)
    fast = simulate(replace(base, tyre_table=flat), deterministic=True)
    assert (slow.finish_time_s - fast.finish_time_s > 100).all()


def test_stops_made_before_the_state_do_not_index_past_the_plan() -> None:
    state = replace(STATE, stops=(3, 0, 0, 0, 0, 0))
    result = simulate(replace(race(), state=state), iterations=10, seed=2)
    assert result.stops[:, 0].min() == 4  # three before, one planned


def test_a_car_in_the_pit_lane_holds_nobody_up() -> None:
    # Car 0 leads and pits on lap 12; cars 1 and 2 are 1 s apart behind it.
    plans: dict[str, tuple[Stint, ...]] = {"d0": (Stint(0, "medium"), Stint(12, "hard"))}
    setup = replace(
        race(cars=3, pace=(0.0, 0.0, 0.0), strategy=(Stint(0, "medium"),)),
        state=RaceState(10, (0.0, 1.0, 2.0), (11.0, 11.0, 11.0), (0, 0, 0)),
    ).with_strategies(plans)
    result = simulate(setup, deterministic=True, trace=True)
    trace = result.race_time_by_lap
    assert trace is not None
    lap_12 = trace[0, :, 12] - trace[0, :, 11]
    # Cars 1 and 2 run a normal lap; only car 0 pays the pit loss.
    assert lap_12[0] - lap_12[1] > 15
    assert abs(lap_12[2] - lap_12[1]) < 1.0
