"""The M05 optimiser on a synthetic mid-race setup."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from apex.simulation.engine import SC, RaceSetup, Stint
from apex.simulation.snapshot import CarState, RaceSnapshot, with_stop_policy
from apex.strategy.optimiser import (
    MAX_STINT,
    Comparison,
    Optimiser,
    OptimiserConfig,
    Plan,
    action_of,
    call_of,
    candidate_plans,
    carried,
    perturbations,
    plan_time,
    points_of,
    preselect,
    race_context,
)
from tests.unit.simulation.test_engine import race
from tests.unit.simulation.test_stop_policy_engine import mid, stop_curve

CONFIG = OptimiserConfig(
    stages=((8, 60), (4, 120), (3, 300)), sensitivity_iterations=80, sensitivity_options=2
)


def setup(lap: int = 10, neutral: int = 0, wear: float = 0.08) -> RaceSetup:
    table = {c: tuple(wear * a for a in range(60)) for c in MAX_STINT}
    base = replace(mid(lap=lap, neutral=neutral), tyre_table=table)
    return with_stop_policy(base, stop_curve(green=-3.0), "d2")


def test_every_candidate_is_legal() -> None:
    plans = candidate_plans(10, 57, "medium", 10.0, rule_met=False)
    assert len(plans) == len(set(plans))
    assert () not in plans
    for plan in plans:
        tyres = ["medium", *(c for _, c in plan)]
        assert len(set(tyres)) >= 2
        laps = [10, *(lap for lap, _ in plan), 57]
        assert laps == sorted(set(laps))
        lengths = np.diff(laps).tolist()
        lengths[0] += 10
        assert all(n <= MAX_STINT[c] for n, c in zip(lengths, tyres, strict=True))
    # One stop for each kind of tyre that can be fitted at once.
    assert ((11, "hard"),) in plans
    assert all(p[0] != (11, "medium") or len(p) == 2 for p in plans)


def test_candidates_at_the_edges() -> None:
    assert () in candidate_plans(40, 57, "hard", 20.0, rule_met=True)
    # A worn tyre that cannot reach the flag still gets options.
    worn = candidate_plans(50, 57, "soft", 40.0, rule_met=False)
    assert worn
    assert all(p and p[0][0] <= 53 for p in worn)


def test_plan_time_adds_wear_and_stops() -> None:
    base = setup(lap=10)
    tyre, pit = plan_time(base, 2, ())
    assert tyre == pytest.approx(0.08 * sum(range(11, 31)))
    assert pit == 0.0
    tyre, pit = plan_time(base, 2, ((20, "hard"),))
    assert tyre == pytest.approx(0.08 * (sum(range(11, 21)) + sum(range(1, 11))))
    assert pit == pytest.approx(22.0)
    # Cheap under the current safety car, full price later.
    assert plan_time(setup(neutral=SC), 2, ((11, "hard"),))[1] == pytest.approx(22.0 * 0.55)
    assert plan_time(setup(neutral=SC), 2, ((15, "hard"),))[1] == pytest.approx(22.0)


def test_preselection_keeps_stopping_now_on_every_tyre() -> None:
    plans = candidate_plans(10, 30, "medium", 10.0, rule_met=False)
    kept = preselect(setup(), 2, plans, 6)
    assert len(kept) == 6
    assert {p[0][1] for p in kept if p[0][0] == 11} == {"soft", "medium", "hard"}
    assert len({p[0] for p in kept}) == len(kept)


def test_points() -> None:
    assert points_of(np.array([1, 2, 10, 11, 20])).tolist() == [25, 18, 1, 0, 0]
    assert points_of(np.array([3, 4])).tolist() == [15, 12]


def test_decision_is_reproducible_whatever_the_threads() -> None:
    one = Optimiser(setup(), "d2", replace(CONFIG, threads=1)).decide(False)
    four = Optimiser(setup(), "d2", replace(CONFIG, threads=4)).decide(False)
    assert one == four
    assert one.options[0] == one.chosen
    assert one.chosen.gap_to_best == 0.0
    assert all(o.gap_to_best <= 0 for o in one.options)
    assert [o.score for o in one.options] == sorted((o.score for o in one.options), reverse=True)
    assert one.position == 3
    assert len(one.sensitivity) == len(perturbations(0))
    # Stopping now is always among the finalists, next to the best alternative.
    assert any(o.plan and o.plan[0][0] == 11 for o in one.options)
    assert any(not o.plan or o.plan[0][0] != 11 for o in one.options)


def test_low_wear_means_staying_out_and_high_wear_means_stopping() -> None:
    def decide(wear: float) -> tuple[tuple[int, str], ...]:
        base = setup(wear=wear)
        base = replace(base, cars=tuple(replace(c, second_compound=True) for c in base.cars))
        return Optimiser(base, "d2", CONFIG).decide(True, sensitivity=False).chosen.plan

    assert decide(0.0) == ()
    assert decide(0.6) != ()


def test_a_needed_stop_is_made_under_the_safety_car() -> None:
    decision = Optimiser(setup(neutral=SC), "d2", CONFIG).decide(False, sensitivity=False)
    assert decision.action.startswith("pit now")


def test_risk_weight_moves_the_score_towards_the_worst_outcomes() -> None:
    values = np.arange(100, dtype=float)
    neutral = Optimiser(setup(), "d2", CONFIG)
    averse = Optimiser(setup(), "d2", replace(CONFIG, risk_weight=1.0))
    assert neutral.score(values) == pytest.approx(49.5)
    assert averse.score(values) == pytest.approx(9.5)


def test_bad_input_is_rejected() -> None:
    with pytest.raises(ValueError, match="mid-race"):
        Optimiser(race(), "d2")
    with pytest.raises(LookupError, match="not running"):
        Optimiser(setup(), "nobody")


def test_actions_in_words() -> None:
    assert action_of((), 10) == "stay out to the flag"
    assert action_of(((11, "hard"),), 10) == "pit now for hard"
    assert action_of(((20, "soft"),), 10) == "stay out, pit on lap 20 for soft"


def test_perturbations_change_one_assumption() -> None:
    base = setup()
    changes = perturbations(2)
    assert changes["pit loss 10 % higher"](base).pit_loss_s == pytest.approx(24.2)
    worn = changes["tyre wear 25 % higher"](base).tyre_table
    assert worn is not None
    assert worn["hard"][1] == pytest.approx(0.08)
    assert worn["hard"][11] == pytest.approx(0.08 + 1.25 * 0.8)
    faster = changes["car faster than estimated"](base)
    assert faster.cars[2].pace_pct < base.cars[2].pace_pct
    assert faster.cars[1] == base.cars[1]


def snapshot(status: str = "green", lap: int = 20) -> RaceSnapshot:
    def car(name: str, place: int, time: float, age: float, used: tuple[str, ...]) -> CarState:
        return CarState(name, place, time, False, 0, "hard", age, 1, None, used=used)

    both = ("hard", "medium")
    cars = (
        car("a", 1, 0.0, 10, both),
        car("b", 2, 10.0, 10, both),
        car("c", 3, 12.0, 10, both),
        car("d", 4, 13.0, 25, ("hard",)),
        car("e", 5, 14.0, 10, both),
    )
    return RaceSnapshot("2025-01-R", "test", lap, 60, status, 35.0, cars)


def test_context_labels() -> None:
    assert race_context(snapshot(), "a") == ("clean air",)
    assert race_context(snapshot(), "d") == (
        "traffic ahead",
        "attacking",
        "defending",
        "older tyres than nearby cars",
        "second compound still needed",
    )
    late = race_context(snapshot("safety_car", 50), "a")
    assert late == ("safety_car", "clean air", "late race")


def test_rivals_keep_the_policy_and_the_focus_gets_the_plan() -> None:
    optimiser = Optimiser(setup(), "d2", CONFIG)
    stints = optimiser.strategy(((15, "hard"),))
    assert stints[:2] == (Stint(0, "medium"), Stint(15, "hard"))
    assert len(stints) == len(optimiser.strategy(()))
    assert [c.policy for c in optimiser.setup.cars] == [True, True, False, True, True, True]


# Keeping to the advice given before -----------------------------------------------


def test_an_earlier_plan_is_carried_along() -> None:
    plan = ((15, "hard"),)
    assert carried(plan, 12, 57, "medium", 12.0, False) == plan
    assert carried(plan, 17, 57, "medium", 17.0, False) == ((18, "hard"),), "made at once"
    assert carried((), 30, 57, "hard", 10.0, True) == ()


def test_a_plan_that_became_impossible_is_not_carried() -> None:
    assert carried((), 30, 57, "hard", 10.0, False) is None, "one compound only"
    assert carried(((56, "hard"),), 56, 57, "medium", 10.0, False) is None, "no lap left"
    assert carried((), 10, 57, "soft", 10.0, True) is None, "the tyre does not last"


def test_the_plan_before_is_kept_unless_clearly_beaten() -> None:
    optimiser = Optimiser(setup(), "d2", CONFIG)
    fresh = optimiser.decide(False, sensitivity=False)
    second = fresh.options[1].plan
    now = ((11, "soft"), (14, "hard"))
    found = optimiser.compare([fresh.chosen.plan, second, now])
    assert call_of(fresh.chosen.plan, 10) is None
    assert call_of(now, 10) == "soft"
    assert found.choice(now) == fresh.chosen.plan, "clearly beaten"
    assert found.choice(now, margin=50.0) == now
    assert found.choice(second, margin=50.0) == fresh.chosen.plan, "same call: refined freely"
    assert found.choice(None) == fresh.chosen.plan
    stubborn = Optimiser(setup(), "d2", replace(CONFIG, keep_margin=50.0))
    first, *others = stubborn.compare([fresh.chosen.plan, now]).ranked(now)
    assert (first.plan, first.gap_to_best) == (now, 0.0)
    assert others[0].gap_to_best > 0


def test_an_extra_stop_must_be_clearly_better_when_asked() -> None:
    """The caution rule of Milestone 36 (off by default)."""
    none: Plan = ()
    one, two = ((12, "hard"),), ((12, "hard"), (20, "soft"))
    rng = np.random.default_rng(1)
    base = rng.normal(5.0, 1.0, 400)
    values = {none: base, one: base + rng.normal(0.01, 1.0, 400), two: base - 1.0}

    def pick(z: float | None, **changed: np.ndarray) -> Plan:
        optimiser = Optimiser(setup(), "d2", replace(CONFIG, extra_stop_z=z))
        mine = values if not changed else {**values, one: changed["one"]}
        return Comparison(optimiser, mine, {}, 400).choice()

    noisy = base + 0.01 + np.tile([-1.0, 1.0], 200)
    assert pick(None, one=noisy) == one, "the higher mean wins without the rule"
    assert pick(2.0, one=noisy) == none, "within noise: the plan with fewer stops"
    assert pick(2.0, one=base + 0.5) == one, "clearly better: the extra stop stays"


def test_a_passed_over_extra_stop_is_not_called_a_kept_plan() -> None:
    plain = Optimiser(setup(), "d2", CONFIG).decide(True, sensitivity=False)
    few, more = replace(plain.chosen, plan=()), replace(plain.chosen, plan=((12, "hard"),))
    passed = replace(plain, chosen=few, options=(few, replace(more, gap_to_best=0.02)))
    assert (passed.kept, passed.cautious) == (False, passed.options[1])
    worse = replace(plain, chosen=few, options=(few, replace(more, gap_to_best=-0.02)))
    assert worse.cautious is None


def test_the_best_plan_with_fewer_stops_reaches_the_last_round() -> None:
    optimiser = Optimiser(setup(), "d2", replace(CONFIG, extra_stop_z=2.0))
    plans = optimiser.candidates(True)
    found = optimiser.finalists(plans)
    plain = Optimiser(setup(), "d2", CONFIG).finalists(plans)
    most = max(len(p) for p in found)
    assert most == 0 or any(len(p) < most for p in found)
    assert len(found) <= len(plain) + 1


def test_a_kept_plan_is_the_chosen_one_and_says_so() -> None:
    plain = Optimiser(setup(), "d2", CONFIG).decide(False, sensitivity=False)
    stubborn, now = replace(CONFIG, keep_margin=50.0), ((11, "hard"),)
    kept = Optimiser(setup(), "d2", stubborn).decide(False, sensitivity=False, previous=now)
    assert call_of(kept.chosen.plan, 10) == "hard"
    assert (kept.previous, kept.kept) == (now, True)
    same = Optimiser(setup(), "d2", stubborn).decide(
        False, sensitivity=False, previous=plain.chosen.plan
    )
    assert not same.kept
    assert same.options == plain.options


def test_an_old_plan_with_the_same_call_does_not_compete() -> None:
    """Its later stop would only win by chance: later stops come from the fresh plans."""
    optimiser = Optimiser(setup(), "d2", CONFIG)
    finalists = optimiser.finalists(optimiser.candidates(False))
    plain = optimiser.options(optimiser.candidates(False))
    assert any(call_of(p, 10) is None for p in finalists)
    old = next(((lap, "hard"),) for lap in range(13, 40) if ((lap, "hard"),) not in finalists)
    assert optimiser.options(optimiser.candidates(False), old) == plain
    found = optimiser.compare([*finalists, old])
    assert found.choice(old, finalists, margin=0.0, z=0.0) in finalists


def test_a_decision_can_be_given_up() -> None:
    def stop() -> None:
        raise InterruptedError

    with pytest.raises(InterruptedError):
        Optimiser(setup(), "d2", CONFIG, stop).decide(False)


def with_safety_cars(chance: float, wear: float = 0.12) -> RaceSetup:
    base = setup(wear=wear)
    laps = base.laps + 1
    return replace(base, hazard_green=(chance,) * laps, hazard_restart=(chance,) * laps)


def test_every_plan_may_take_a_cheap_stop() -> None:
    config = replace(CONFIG, cheap_stops=("hard", "medium"), cheap_iterations=200)
    base = with_safety_cars(0.08, wear=0.6)
    plain, free = Optimiser(base, "d2", CONFIG), Optimiser(base, "d2", config)
    early, late = ((12, "hard"),), ((15, "hard"), (22, "medium"))
    plans: list[Plan] = [early, late]
    before = {o.plan: o for o in plain.compare(plans).ranked()}
    after = {o.plan: o for o in free.compare(plans).ranked()}
    assert all(o.cheap_stop is None for o in before.values())
    assert after[early].cheap_stop == "hard", "its last stint is long"
    assert after[early].score > before[early].score + 0.5
    assert after[late].score == before[late].score, "nothing left to gain"


def test_a_cheap_stop_needs_a_safety_car() -> None:
    config = replace(CONFIG, cheap_stops=("hard",), cheap_iterations=100)
    calm = with_safety_cars(0.0)
    plans: list[Plan] = [((20, "hard"),), ((21, "hard"),)]
    for options in (Optimiser(calm, "d2", c).compare(plans).ranked() for c in (CONFIG, config)):
        assert all(o.cheap_stop is None for o in options)
    a, b = (Optimiser(calm, "d2", c).decide(False) for c in (CONFIG, config))
    assert a == b


def test_sensitivity_keeps_each_plans_cheap_stop() -> None:
    config = replace(CONFIG, cheap_stops=("hard", "medium"), cheap_iterations=100)
    decision = Optimiser(with_safety_cars(0.08), "d2", config).decide(False)
    assert len(decision.sensitivity) == len(perturbations(2))
    assert {c.best for c in decision.sensitivity} <= {o.plan for o in decision.options}
