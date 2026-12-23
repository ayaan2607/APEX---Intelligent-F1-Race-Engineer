"""The field closing up lap by lap behind a safety car (Milestone 33)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import polars as pl
import pytest

from apex.simulation.engine import GREEN, SC, VSC, RaceSetup, RaceState, Stint, simulate
from apex.simulation.setup import GRADUAL_CLOSING
from apex.simulation.snapshot import _safety_car_laps
from tests.unit.simulation.test_engine import race

STAY = (Stint(0, "medium"),)


def behind_the_safety_car(*laps: int, status: int = SC, sc_laps: int = 0) -> RaceSetup:
    """Three equal cars 20 s apart after lap 10, with a known safety car on ``laps``."""
    base = race(cars=3, pace=(0.0,) * 3, strategy=STAY)
    schedule = tuple(status if lap in laps else GREEN for lap in range(base.laps + 1))
    now = status if 11 in laps else GREEN
    state = RaceState(
        10, (0.0, 20.0, 40.0), (11.0,) * 3, (0,) * 3, now, int(now != GREEN), 999, sc_laps
    )
    return replace(base, state=state, neutral_schedule=schedule)


def gaps(setup: RaceSetup, lap: int) -> np.ndarray:
    trace = simulate(setup, deterministic=True, trace=True).race_time_by_lap
    assert trace is not None
    return np.asarray(trace[0, :, lap] - trace[0, 0, lap])


def test_without_the_setting_the_field_closes_up_at_once() -> None:
    np.testing.assert_allclose(gaps(behind_the_safety_car(12, 13), 12), [0.0, 0.8, 1.6])


def test_the_gap_beyond_the_settled_one_shrinks_by_the_given_shares() -> None:
    setup = replace(behind_the_safety_car(12, 13, 14, 15), sc_closing=(1.5, 0.5, 0.0))
    before = gaps(setup, 11)
    settled = np.array([0.0, 0.8, 1.6])
    first = settled + 1.5 * (before - settled)
    np.testing.assert_allclose(gaps(setup, 12), first)
    np.testing.assert_allclose(gaps(setup, 13), settled + 0.5 * (first - settled))
    np.testing.assert_allclose(gaps(setup, 14), settled, atol=1e-9)
    np.testing.assert_allclose(gaps(setup, 15), settled, atol=1e-9)


def test_a_safety_car_already_out_continues_where_it_is() -> None:
    setup = replace(behind_the_safety_car(11, 12, sc_laps=2), sc_closing=(1.5, 0.5, 0.0))
    np.testing.assert_allclose(gaps(setup, 11), [0.0, 0.8, 1.6], atol=1e-9)


def test_a_vsc_keeps_the_gaps() -> None:
    setup = behind_the_safety_car(12, 13, status=VSC)
    np.testing.assert_array_equal(gaps(setup, 13), gaps(replace(setup, sc_closing=(0.5,)), 13))


def test_a_green_race_does_not_depend_on_the_setting() -> None:
    setup = behind_the_safety_car()
    new = replace(setup, sc_closing=GRADUAL_CLOSING)
    old_run, new_run = simulate(setup, 50, seed=3), simulate(new, 50, seed=3)
    np.testing.assert_array_equal(old_run.finish_time_s, new_run.finish_time_s)


def test_a_drawn_safety_car_starts_with_both_first_shares() -> None:
    # Certain deployment on lap 11, a green lap: lap 12 is the second safety-car lap.
    base = replace(behind_the_safety_car(), neutral_schedule=None)
    sure = tuple(1.0 if lap == 11 else 0.0 for lap in range(base.laps + 1))
    setup = replace(
        base,
        hazard_green=sure,
        hazard_restart=sure,
        sc_share=(1.0,) * (base.laps + 1),
        sc_durations=(2,),
        retire_per_lap=0.0,
        lap_noise_s=0.0,
        sc_closing=(1.5, 0.4, 0.0),
    )
    cars = tuple(replace(c, pace_sd_pct=0.0) for c in setup.cars)
    result = simulate(replace(setup, cars=cars), 4, seed=1, trace=True)
    trace = result.race_time_by_lap
    assert trace is not None
    assert (result.sc_count == 1).all()
    settled = np.array([0.0, 0.8, 1.6])
    before = trace[0, :, 11] - trace[0, 0, 11]
    after = trace[0, :, 12] - trace[0, 0, 12]
    np.testing.assert_allclose(after, settled + 0.6 * (before - settled))


def test_a_retired_car_does_not_disturb_the_others() -> None:
    setup = replace(behind_the_safety_car(12, 13), sc_closing=(1.0, 0.5))
    cars = (setup.cars[0], replace(setup.cars[1], retire_lap=11), setup.cars[2])
    trace = simulate(replace(setup, cars=cars), deterministic=True, trace=True).race_time_by_lap
    assert trace is not None
    assert np.isinf(trace[0, 1, 13])
    assert np.isfinite(trace[0, [0, 2], 13]).all()


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        (("green", "green", "green"), 0),
        (("green", "green", "safety_car"), 1),
        (("green", "safety_car", "safety_car"), 2),
        (("safety_car", "green", "safety_car"), 1),
        (("safety_car", "safety_car", "green"), 0),
    ],
)
def test_safety_car_laps_already_run_are_counted(statuses: tuple[str, ...], expected: int) -> None:
    # The row of lap n + 1 holds the status at the end of lap n.
    rows = pl.DataFrame(
        [
            {"lap": lap + 2, "order_at_line": place, "track_status": status}
            for lap, status in enumerate(statuses)
            for place in (1, 2, 3)
        ]
    )
    assert _safety_car_laps(rows, len(statuses)) == expected
