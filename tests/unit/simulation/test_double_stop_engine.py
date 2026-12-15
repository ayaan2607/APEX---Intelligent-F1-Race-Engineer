"""Engine: two teammates in one pit box, and alternatives for two cars at once."""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from apex.simulation.engine import RaceSetup, Stint, simulate
from tests.unit.simulation.test_stop_policy_engine import mid

NEVER = 10_000


def _pair(gap: float, teams: tuple[str | None, str | None], separation: float = 7.0) -> RaceSetup:
    """Two cars ``gap`` apart that both stop on the first simulated lap."""
    base = mid(gap=gap, cars=2)
    plan = (Stint(0, "medium"), Stint(11, "hard"))
    cars = tuple(replace(c, strategy=plan, team=t) for c, t in zip(base.cars, teams, strict=True))
    return replace(base, cars=cars, double_stop_s=separation)


def _gaps(setup: RaceSetup) -> np.ndarray:
    times = simulate(setup, 200, 3, trace=True).race_time_by_lap
    assert times is not None
    return np.asarray(times[:, 1, 11] - times[:, 0, 11])


def test_the_second_teammate_waits_for_the_first() -> None:
    plain = _gaps(_pair(1.0, (None, None)))
    team = _gaps(_pair(1.0, ("t", "t")))
    assert team.min() >= 7.0 - 1e-9
    assert np.median(plain) < 4.0
    # Cars of different teams, and a separation of zero, change nothing.
    np.testing.assert_array_equal(_gaps(_pair(1.0, ("t", "u"))), plain)
    np.testing.assert_array_equal(_gaps(_pair(1.0, ("t", "t"), 0.0)), plain)


def test_teammates_far_apart_lose_nothing() -> None:
    np.testing.assert_array_equal(_gaps(_pair(25.0, ("t", "t"))), _gaps(_pair(25.0, (None, None))))


def test_stops_on_different_laps_lose_nothing() -> None:
    def second_on_12(teams: tuple[str | None, str | None]) -> np.ndarray:
        setup = _pair(1.0, teams)
        later: tuple[Stint, ...] = (Stint(0, "medium"), Stint(12, "hard"))
        return simulate(setup.with_strategies({"d1": later}), 50, 3).finish_time_s

    np.testing.assert_array_equal(second_on_12(("t", "t")), second_on_12((None, None)))


def test_alternatives_for_two_cars_equal_separate_runs() -> None:
    setup = _pair(1.0, ("t", "t"))
    hard, soft = (Stint(0, "medium"), Stint(11, "hard")), (Stint(0, "medium"), Stint(20, "soft"))
    pairs: list[dict[str, tuple[Stint, ...]]] = [
        {"d0": a, "d1": b} for a in (hard, soft) for b in (hard, soft)
    ]
    together = simulate(setup, 40, 5, variants=pairs).position.reshape(4, 40, 2)
    for k, pair in enumerate(pairs):
        alone = simulate(setup.with_strategies(pair), 40, 5)
        np.testing.assert_array_equal(together[k], alone.position)
