"""Engine: cars that follow the stop policy, reactions and replayed races."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from apex.models.protocols import StopCurve
from apex.simulation.engine import SC, VSC, RaceSetup, RaceState, Stint, simulate
from apex.simulation.snapshot import with_stop_policy
from tests.unit.simulation.test_engine import LAPS, race

NO = -50.0
TABLE = {c: tuple(0.08 * a for a in range(60)) for c in ("soft", "medium", "hard")}


def stop_curve(covered: float = 0.0, **levels: float) -> StopCurve:
    """Constant logits per status; the next tyre is hard, or medium after hard."""
    logit = np.full((5, 3, 2, 3, 71, LAPS + 1), NO)
    for i, name in enumerate(("green", "sc", "vsc", "sc_first", "vsc_first")):
        logit[i] = levels.get(name, NO)
    nxt = np.zeros((3, 2, 3, 3))
    nxt[0, :, :, 1] = 1.0
    nxt[1:, :, :, 0] = 1.0
    return StopCurve(logit, covered, 5.0, ("hard", "medium", "soft"), nxt, (0.5, 0.25))


def mid(lap: int = 10, neutral: int = 0, gap: float = 3.0, cars: int = 6) -> RaceSetup:
    return replace(
        race(cars=cars, pace=(0.0,) * cars, strategy=(Stint(0, "medium"),)),
        state=RaceState(
            lap,
            tuple(gap * k for k in range(cars)),
            (lap + 1.0,) * cars,
            (0,) * cars,
            neutral,
            1 if neutral else 0,
        ),
        tyre_table=TABLE,
    )


def test_policy_cars_meet_the_two_compound_rule_at_the_latest_moment() -> None:
    result = simulate(with_stop_policy(mid(), stop_curve()), 40, 3)
    assert (result.stops == 1).all()
    met = mid()
    met = replace(met, cars=tuple(replace(c, second_compound=True) for c in met.cars))
    assert (simulate(with_stop_policy(met, stop_curve()), 40, 3).stops == 0).all()


def test_policy_cars_pit_when_a_safety_car_comes_out() -> None:
    schedule = [0] * (LAPS + 1)
    schedule[15] = schedule[16] = SC
    setup = replace(
        with_stop_policy(mid(), stop_curve(sc_first=50.0)), neutral_schedule=tuple(schedule)
    )
    trace = simulate(setup, 20, 3, trace=True)
    assert (trace.stops == 1).all()
    assert (trace.sc_count == 0).all()
    quiet = replace(setup, neutral_schedule=(0,) * (LAPS + 1))
    late = simulate(quiet, 20, 3, trace=True)
    assert trace.race_time_by_lap is not None
    assert late.race_time_by_lap is not None
    # The stop is made on lap 15 only when the safety car is out.
    assert trace.race_time_by_lap[0, 0, 15] > late.race_time_by_lap[0, 0, 15] + 10


def test_a_neutralisation_in_progress_is_not_a_new_deployment() -> None:
    setup = with_stop_policy(mid(neutral=SC), stop_curve(sc_first=50.0))
    trace = simulate(setup, 10, 3, trace=True)
    plain = simulate(with_stop_policy(mid(neutral=SC), stop_curve()), 10, 3, trace=True)
    np.testing.assert_array_equal(trace.position, plain.position)


def test_a_car_covers_the_stop_of_the_car_behind() -> None:
    def stops_by_lap_14(covered: float, gap: float) -> float:
        base = mid(gap=gap, cars=2)
        cars = (
            base.cars[0],
            replace(base.cars[1], strategy=(Stint(0, "medium"), Stint(12, "hard"))),
        )
        setup = with_stop_policy(replace(base, cars=cars), stop_curve(covered), focus="d1")
        result = simulate(setup, 100, 3, trace=True)
        assert result.race_time_by_lap is not None
        lead = result.race_time_by_lap[:, 0, 14] - result.race_time_by_lap[:, 0, 12]
        return float(np.mean(lead > 195.0))

    assert stops_by_lap_14(100.0, 2.0) == 1.0
    assert stops_by_lap_14(0.0, 2.0) == 0.0
    assert stops_by_lap_14(100.0, 9.0) == 0.0


def test_planned_stops_react_only_to_new_neutralisations_and_only_if_allowed() -> None:
    plan = (Stint(0, "medium"), Stint(20, "hard"))
    base = replace(mid(), sc_pit_window=8, pit_neutral_factor=0.4)
    base = base.with_strategies({c.driver_id: plan for c in base.cars})
    schedule = [0] * (LAPS + 1)
    schedule[14] = VSC
    base = replace(base, neutral_schedule=tuple(schedule))

    def stopped_by(setup: RaceSetup, lap: int) -> bool:
        result = simulate(setup, 5, 1, trace=True)
        assert result.race_time_by_lap is not None
        fixed = simulate(replace(setup, sc_pit_window=0), 5, 1, trace=True)
        assert fixed.race_time_by_lap is not None
        return bool(
            (result.race_time_by_lap[:, 0, lap] > fixed.race_time_by_lap[:, 0, lap] + 5).all()
        )

    assert stopped_by(base, 14)
    fixed_cars = tuple(replace(c, reacts=False) for c in base.cars)
    assert not stopped_by(replace(base, cars=fixed_cars), 14)
    # Already neutral when the plan was chosen: the plan stands.
    current = replace(mid(neutral=VSC), sc_pit_window=12).with_strategies(
        {c.driver_id: plan for c in base.cars}
    )
    assert not stopped_by(current, 11)


def test_known_retirements_are_replayed() -> None:
    base = mid()
    cars = (replace(base.cars[0], retire_lap=17), *base.cars[1:])
    result = simulate(replace(base, cars=cars), 30, 2)
    assert (result.laps_completed[:, 0] == 17).all()
    assert (result.position[:, 0] == 6).all()


def test_new_streams_do_not_change_existing_draws() -> None:
    base = mid()
    with_unused = replace(base, stop_curve=stop_curve())
    np.testing.assert_array_equal(
        simulate(base, 50, 9).finish_time_s, simulate(with_unused, 50, 9).finish_time_s
    )


def test_bad_setups_are_rejected() -> None:
    policy = with_stop_policy(mid(), stop_curve())
    with pytest.raises(ValueError, match="no stop curve"):
        simulate(replace(policy, stop_curve=None), 5)
    with pytest.raises(ValueError, match="entry per lap"):
        simulate(replace(mid(), neutral_schedule=(0, 0)), 5)
    short = replace(stop_curve(), logit=stop_curve().logit[..., :20])
    with pytest.raises(ValueError, match="shorter race"):
        simulate(replace(policy, stop_curve=short), 5)


def test_variants_equal_separate_runs() -> None:
    setup = with_stop_policy(mid(), stop_curve(green=-2.0), focus="d2")
    plans = [
        (Stint(0, "medium"), Stint(12, "hard")),
        (Stint(0, "medium"), Stint(20, "soft")),
        (Stint(0, "medium"), Stint(900, "medium")),
    ]
    together = simulate(setup, 40, 5, variants=[{"d2": p} for p in plans])
    for i, plan in enumerate(plans):
        alone = simulate(setup.with_strategies({"d2": plan}), 40, 5)
        block = slice(40 * i, 40 * (i + 1))
        np.testing.assert_array_equal(together.position[block], alone.position)
        np.testing.assert_array_equal(together.finish_time_s[block], alone.finish_time_s)
    with pytest.raises(ValueError, match="one length"):
        simulate(setup, 5, variants=[{"d2": plans[0]}, {"d2": plans[0][:1]}])
    with pytest.raises(ValueError, match="mid-race"):
        simulate(race(), 5, variants=[{"d2": p} for p in plans])


def test_fresher_tyres_help_to_pass() -> None:
    base = mid(lap=10)
    assert base.state is not None
    curve = replace(base.pass_curve, fresher=1.5, older=-1.5)
    ages = [20.0] * len(base.cars)
    even = replace(base, state=replace(base.state, tyre_age=tuple(ages)))
    ages[2] = 2.0
    fresh = replace(base, state=replace(base.state, tyre_age=tuple(ages)))

    def place(setup: RaceSetup) -> float:
        return float(simulate(setup, 2000, seed=3).position[:, 2].mean())

    # With the terms the fresh set gains places beyond what its pace gives.
    helped = place(replace(fresh, pass_curve=curve)) - place(replace(even, pass_curve=curve))
    usual = place(fresh) - place(even)
    assert helped < usual - 0.05


def test_rivals_react_when_the_simulation_starts_as_a_safety_car_comes_out() -> None:
    for neutral, first in ((SC, "sc_first"), (VSC, "vsc_first")):
        setup = with_stop_policy(mid(neutral=neutral), stop_curve(**{first: 50.0}))
        assert setup.state is not None
        now = replace(setup, state=replace(setup.state, neutral_first=True))
        assert (_stops_after_a_lap(now) == 1).all()
        assert (_stops_after_a_lap(setup) == 0).all()


def test_only_the_first_lap_counts_as_the_one_it_comes_out_on() -> None:
    setup = with_stop_policy(mid(neutral=SC), stop_curve(sc=50.0))
    assert setup.state is not None
    setup = replace(setup, state=replace(setup.state, neutral_first=True))
    schedule = [0] * (LAPS + 1)
    schedule[11] = schedule[12] = SC
    trace = simulate(replace(setup, neutral_schedule=tuple(schedule)), 20, 3, trace=True)
    assert trace.stops_by_lap is not None
    assert (trace.stops_by_lap[:, :, 11] == 0).all()
    assert (trace.stops_by_lap[:, :, 12] == 1).all()


def test_the_mark_means_nothing_under_green() -> None:
    setup = with_stop_policy(mid(), stop_curve(sc_first=50.0, vsc_first=50.0))
    assert setup.state is not None
    marked = replace(setup, state=replace(setup.state, neutral_first=True))
    assert (simulate(marked, 40, 3).position == simulate(setup, 40, 3).position).all()


def _stops_after_a_lap(setup: RaceSetup) -> np.ndarray:
    assert setup.state is not None
    trace = simulate(setup, 20, 3, trace=True)
    assert trace.stops_by_lap is not None
    return np.asarray(trace.stops_by_lap[:, :, setup.state.lap + 1])
