"""Joint decisions for two teammates on a synthetic race."""

from __future__ import annotations

from dataclasses import replace

import pytest

from apex.simulation.engine import SC, RaceSetup
from apex.simulation.snapshot import with_stop_policy
from apex.strategy.optimiser import MAX_STINT, Optimiser, call_of
from apex.strategy.team import (
    TeamConfig,
    TeamDecision,
    TeamOptimiser,
    delayed,
    kind_of,
    with_teams,
)
from tests.unit.simulation.test_stop_policy_engine import mid, stop_curve
from tests.unit.strategy.test_optimiser import CONFIG as SINGLE

CONFIG = TeamConfig(
    optimiser=SINGLE, stages=((64, 40), (6, 120), (3, 300)), sensitivity_iterations=40
)
TEAMS = {"d0": "x", "d1": "x", "d2": "y", "d3": "y", "d4": "z", "d5": "z"}


def setup(double_stop: float = 7.0, neutral: int = 0, gap: float = 1.0) -> RaceSetup:
    table = {c: tuple(0.08 * a for a in range(60)) for c in MAX_STINT}
    base = replace(mid(neutral=neutral, gap=gap), tyre_table=table)
    return with_teams(with_stop_policy(base, stop_curve(green=-3.0)), TEAMS, double_stop)


def test_the_choice_is_allowed_and_never_worse_than_separate_decisions() -> None:
    decision = TeamOptimiser(setup(neutral=SC), ("d2", "d3"), CONFIG).decide((False, False))
    chosen, plain = decision.chosen, next(o for o in decision.options if o.separate)
    assert decision.options[0] is chosen
    assert chosen.allowed
    assert chosen.gain >= 0
    assert (plain.gain, plain.gain_se) == (0.0, 0.0)
    assert [c.change for c in plain.cars] == [0.0, 0.0]
    assert plain.pair == tuple(d.chosen.plan for d in decision.separate)
    assert decision.coordinated == (chosen is not plain)
    assert bool(decision.sensitivity) == decision.coordinated
    assert chosen.points == pytest.approx(sum(c.points for c in chosen.cars))
    if decision.coordinated:
        assert chosen.gain > 2 * chosen.gain_se
        assert min(c.change for c in chosen.cars) >= -CONFIG.driver_limit


def test_separate_decisions_are_those_of_the_single_car_optimiser() -> None:
    base = setup()
    decision = TeamOptimiser(base, ("d2", "d3"), CONFIG).decide((False, False), False)
    plain = replace(base, double_stop_s=0.0)
    cars = tuple(replace(c, policy=c.driver_id != "d2") for c in plain.cars)
    alone = Optimiser(replace(plain, cars=cars), "d2", SINGLE).decide(False, sensitivity=False)
    assert decision.separate[0] == alone


def test_the_decision_does_not_depend_on_the_threads() -> None:
    def decide(threads: int) -> TeamDecision:
        config = replace(CONFIG, optimiser=replace(SINGLE, threads=threads))
        return TeamOptimiser(setup(neutral=SC), ("d2", "d3"), config).decide((False, False))

    assert decide(1) == decide(4)


def test_a_driver_limit_of_zero_protects_both_cars() -> None:
    strict = replace(CONFIG, driver_limit=0.0)
    decision = TeamOptimiser(setup(20.0, SC), ("d2", "d3"), strict).decide((False, False), False)
    assert min(c.change for c in decision.chosen.cars) >= 0.0


def test_a_slow_second_stop_makes_stopping_together_worse() -> None:
    def gain(double_stop: float) -> float:
        team = TeamOptimiser(setup(double_stop), ("d2", "d3"), CONFIG)
        together = (((11, "hard"),), ((11, "hard"),))
        staggered = (((11, "hard"),), ((12, "hard"),))
        positions = team.simulate_pairs([staggered, together], 400)
        return float(team._judge(positions, 0)[0][1])

    assert gain(20.0) < gain(0.0)


def test_only_teammates_who_are_running() -> None:
    with pytest.raises(ValueError, match="not teammates"):
        TeamOptimiser(setup(), ("d1", "d2"), CONFIG)
    with pytest.raises(LookupError, match="not running"):
        TeamOptimiser(setup(), ("d2", "nobody"), CONFIG)


def test_kinds_and_delayed_stops() -> None:
    now, later = ((11, "hard"),), ((15, "hard"),)
    assert kind_of((now, now)) == "stop together"
    assert kind_of((now, later)) == "staggered"
    assert kind_of((now, ())) == "one stops"
    assert kind_of(((), ())) == "both stay out"
    assert delayed([later, now], 10) == [((12, "hard"),), ((13, "hard"),)]
    assert delayed([((11, "hard"), (13, "soft"))], 10) == []
    assert delayed([later], 10) == []


def test_the_pair_before_is_kept_unless_clearly_beaten() -> None:
    drivers, rules = ("d2", "d3"), (False, False)
    plain = TeamOptimiser(setup(), drivers, CONFIG).decide(rules, False)
    assert plain.kept is None
    lap = plain.lap
    now = (((lap + 1, "hard"),), plain.chosen.pair[1])
    stubborn = replace(CONFIG, optimiser=replace(SINGLE, keep_margin=50.0))
    found = TeamOptimiser(setup(), drivers, stubborn).decide(rules, False, previous=now)
    assert [call_of(p, found.lap) for p in found.chosen.pair] == [
        call_of(p, found.lap) for p in now
    ]
    assert found.kept is not None
    assert (
        TeamOptimiser(setup(), drivers, stubborn)
        .decide(rules, False, previous=plain.chosen.pair)
        .kept
        is None
    )


def test_an_old_pair_with_the_same_calls_does_not_compete() -> None:
    rules = (False, False)
    plain = TeamOptimiser(setup(), ("d2", "d3"), CONFIG).decide(rules, False)
    calls = [call_of(p, plain.lap) for p in plain.chosen.pair]
    tried = {o.pair for o in plain.options}
    old = next(
        (plain.chosen.pair[0], ((lap, "hard"),))
        for lap in range(plain.lap + 3, 40)
        if (plain.chosen.pair[0], ((lap, "hard"),)) not in tried
    )
    assert [call_of(p, plain.lap) for p in old] == calls
    again = TeamOptimiser(setup(), ("d2", "d3"), CONFIG).decide(rules, False, previous=old)
    assert {o.pair for o in again.options} == tried


def test_a_pair_one_car_cannot_drive_any_more_is_not_kept() -> None:
    stubborn = replace(CONFIG, optimiser=replace(SINGLE, keep_margin=50.0))
    team = TeamOptimiser(setup(), ("d2", "d3"), stubborn)
    found = team.decide((False, False), False, previous=((), ((20, "hard"),)))
    assert found.kept is None
