"""Stops that depend on a safety car, and team orders (Milestone 31)."""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from apex.simulation.engine import (
    GREEN,
    SC,
    NeutralRule,
    RaceSetup,
    Stint,
    TeamOrder,
    simulate,
)
from tests.unit.simulation.test_engine import LAPS, ONE_STOP, race

FOCUS = 2


def with_rule(
    setup: RaceSetup, rule: NeutralRule, strategy: tuple[Stint, ...] = ONE_STOP
) -> RaceSetup:
    cars = list(setup.cars)
    cars[FOCUS] = replace(cars[FOCUS], neutral_rule=rule, strategy=strategy)
    return replace(setup, cars=tuple(cars))


def scheduled(*neutral_laps: int) -> RaceSetup:
    schedule = [GREEN] * (LAPS + 1)
    for lap in neutral_laps:
        schedule[lap] = SC
    return replace(race(), neutral_schedule=tuple(schedule))


def stop_laps(setup: RaceSetup) -> list[int]:
    result = simulate(setup, iterations=4, seed=3, trace=True)
    assert result.stops_by_lap is not None
    made = np.diff(result.stops_by_lap[0, FOCUS, 1:].astype(int))
    return [lap for lap, m in enumerate(made, start=2) if m > 0]


def compound_after(setup: RaceSetup, lap: int) -> str:
    result = simulate(setup, iterations=4, seed=3, trace=True)
    assert result.compound_by_lap is not None
    return result.compounds[int(result.compound_by_lap[0, FOCUS, lap])]


def test_an_extra_stop_is_made_under_a_safety_car_in_the_window() -> None:
    setup = with_rule(scheduled(9, 10), NeutralRule(8, 12, "soft", extra=True))
    assert stop_laps(setup) == [9, 15], "the extra stop, then the planned one"
    assert compound_after(setup, 9) == "soft"
    assert compound_after(setup, 15) == "hard"


def test_the_next_planned_stop_is_brought_forward() -> None:
    setup = with_rule(scheduled(9, 10), NeutralRule(8, 12, "soft"))
    assert stop_laps(setup) == [9]
    assert compound_after(setup, 9) == "soft"


def test_a_rule_that_yields_leaves_a_planned_stop_alone() -> None:
    on_the_lap = scheduled(15, 16)  # the planned stop, on hard tyres, is on lap 15
    plain = with_rule(on_the_lap, NeutralRule(8, 20, "soft", extra=True))
    yielding = with_rule(on_the_lap, NeutralRule(8, 20, "soft", extra=True, yields=True))
    assert (stop_laps(plain), compound_after(plain, 15)) == ([15], "soft")
    assert (stop_laps(yielding), compound_after(yielding, 15)) == ([15], "hard")
    # On any other lap it is the same rule.
    early = with_rule(scheduled(9, 10), NeutralRule(8, 12, "soft", extra=True, yields=True))
    assert stop_laps(early) == [9, 15]


def test_nothing_happens_without_a_safety_car_in_the_window() -> None:
    plain = stop_laps(scheduled(20, 21))
    for extra in (True, False):
        assert stop_laps(with_rule(scheduled(20, 21), NeutralRule(8, 12, "soft", extra))) == plain


def test_the_rule_fires_once() -> None:
    setup = with_rule(scheduled(9, 11), NeutralRule(8, 14, "soft", extra=True))
    assert stop_laps(setup) == [9, 15]


def test_a_rule_without_a_planned_stop_brings_nothing_forward() -> None:
    no_stop = (Stint(0, "medium"),)
    assert stop_laps(with_rule(scheduled(9, 10), NeutralRule(8, 12, "soft"), no_stop)) == []
    extra = with_rule(scheduled(9, 10), NeutralRule(8, 12, "soft", extra=True), no_stop)
    assert stop_laps(extra) == [9]


def test_no_rule_changes_no_number() -> None:
    base = race(hazard=0.05)
    unused = with_rule(base, NeutralRule(50, 60, "soft", extra=True))
    a, b = simulate(base, 300, seed=5), simulate(unused, 300, seed=5)
    np.testing.assert_array_equal(a.finish_time_s, b.finish_time_s)
    ordered = replace(base, team_orders=(TeamOrder(29, "d0", "d1", within_s=0.0),))
    c = simulate(ordered, 300, seed=5)
    assert (c.position == a.position).mean() > 0.99


def test_with_drawn_safety_cars_it_fires_as_often_as_they_come() -> None:
    """One-lap neutralisations at a fixed chance per green lap: the share is known exactly."""
    hazard, first, last = 0.06, 8, 12  # the planned stop (lap 15) lies outside
    setup = replace(
        race(hazard=hazard),
        sc_durations=(1,),
        vsc_durations=(1,),
        hazard_restart=(0.0,) + (hazard,) * LAPS,
    )
    setup = with_rule(setup, NeutralRule(first, last, "soft", extra=True))
    n = 20_000
    result = simulate(setup, n, seed=9, trace=True)
    assert result.stops_by_lap is not None
    stops = result.stops_by_lap[:, FOCUS, :].astype(int)
    fired = (stops[:, last] - stops[:, first - 1]) > 0
    # Lap 1 is green; a green lap deploys with chance ``hazard``, neutralising only the next
    # lap. Mass that is neutral on a lap in the window has fired and is dropped.
    green, neutral = 1.0, 0.0
    for lap in range(2, last + 1):
        green, neutral = green * (1 - hazard) + neutral, green * hazard
        if lap >= first:
            neutral = 0.0
    expected = 1 - (green + neutral)
    se = np.sqrt(expected * (1 - expected) / n)
    assert abs(fired.mean() - expected) < 4 * se, (fired.mean(), expected)


def test_a_team_order_swaps_the_cars_only_when_close() -> None:
    base = race(pace=(0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    plain = simulate(base, 1, seed=1, deterministic=True)
    gaps = plain.finish_time_s[0]
    assert plain.position[0, 1] == 2
    close = replace(base, team_orders=(TeamOrder(29, "d1", "d0", cost_s=0.5, within_s=5.0),))
    swapped = simulate(close, 1, seed=1, deterministic=True)
    assert swapped.position[0, 1] == 1
    assert swapped.position[0, 0] == 2
    assert swapped.finish_time_s[0, 0] - swapped.finish_time_s[0, 1] >= 0.5 - 1e-9
    far = replace(base, team_orders=(TeamOrder(29, "d1", "d0", within_s=0.0),))
    np.testing.assert_array_equal(
        simulate(far, 1, seed=1, deterministic=True).position, plain.position
    )
    del gaps
