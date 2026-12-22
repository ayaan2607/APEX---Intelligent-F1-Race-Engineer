"""The lap trace: stops, tyre age and compound after each lap, and nothing else changed."""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from apex.simulation.engine import RaceState, simulate
from tests.unit.simulation.test_engine import race

STATE = RaceState(
    lap=10,
    race_time_s=(0.0, 1.0, 2.0, 3.0, 4.0, 5.0),
    tyre_age=(11.0,) * 6,
    stops=(0,) * 6,
)


def test_the_trace_follows_each_stop() -> None:
    setup = replace(race(), state=STATE)
    result = simulate(setup, iterations=30, seed=3, trace=True)
    stops, age, fitted = result.stops_by_lap, result.tyre_age_by_lap, result.compound_by_lap
    assert stops is not None
    assert age is not None
    assert fitted is not None
    assert stops.shape == age.shape == fitted.shape == (30, 6, setup.laps + 1)
    # Nothing before the state; the state itself as it was.
    assert (stops[:, :, :10] == -1).all()
    assert np.isnan(age[:, :, :10]).all()
    assert (age[:, :, 10] == 11.0).all()
    assert (stops[:, :, 10] == 0).all()
    # A stop on a lap fits a new tyre (age 1); otherwise the tyre ages one lap.
    made = np.diff(stops[:, :, 10:], axis=2) > 0
    young = age[:, :, 11:]
    older = np.diff(age[:, :, 10:], axis=2)
    alive = np.isfinite(result.race_time_by_lap[:, :, 11:])  # type: ignore[index]
    assert (young[made & alive] == 1.0).all()
    assert np.allclose(older[~made & alive], 1.0)
    # The last lap's counts are the result's.
    np.testing.assert_array_equal(stops[:, :, -1], result.stops)
    names = result.compounds
    planned = {s.compound for c in setup.cars for s in c.strategy}
    assert {names[i] for i in np.unique(fitted[:, :, 10:])} <= planned


def test_the_trace_changes_no_number() -> None:
    setup = replace(race(), state=STATE)
    plain = simulate(setup, iterations=50, seed=9)
    traced = simulate(setup, iterations=50, seed=9, trace=True)
    np.testing.assert_array_equal(plain.position, traced.position)
    np.testing.assert_array_equal(plain.finish_time_s, traced.finish_time_s)
    np.testing.assert_array_equal(plain.stops, traced.stops)
    assert plain.stops_by_lap is None
    assert plain.compounds == ()
