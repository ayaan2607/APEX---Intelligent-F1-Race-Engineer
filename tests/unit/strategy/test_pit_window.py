"""Pit-window evaluator on a synthetic mid-race setup."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from apex.models.response import ResponseModel
from apex.models.window_calibration import WindowCalibration
from apex.simulation.engine import RaceSetup, RaceState, Stint
from apex.strategy.backtest import check_targets, cross_season_scores
from apex.strategy.pit_window import (
    NEVER,
    OVERCUT,
    UNDERCUT,
    PitWindowEvaluator,
    WindowConfig,
    with_stop,
)
from tests.unit.simulation.test_engine import race

# Wear that makes fresh tyres clearly faster: the undercut works at small gaps.
TABLE = {c: tuple(0.08 * a for a in range(60)) for c in ("soft", "medium", "hard")}


def setup(gap: float = 1.0, lap: int = 10) -> RaceSetup:
    times = (0.0, gap, gap + 3.0, gap + 6.0, gap + 9.0, gap + 12.0)
    return replace(
        race(pace=(0.0,) * 6, strategy=(Stint(0, "medium"), Stint(18, "hard"))),
        state=RaceState(lap, times, (lap + 1.0,) * 6, (0,) * 6),
        tyre_table=TABLE,
    )


CONFIG = WindowConfig(iterations=300, seed=5)


def test_with_stop_moves_and_removes_the_next_stop() -> None:
    plan = (Stint(0, "medium"), Stint(18, "hard"), Stint(35, "medium"))
    assert with_stop(plan, 12, None, 10) == (
        Stint(0, "medium"),
        Stint(12, "hard"),
        Stint(35, "medium"),
    )
    assert with_stop(plan, 12, "soft", 10)[1] == Stint(12, "soft")
    assert with_stop(plan, None, None, 10) == (Stint(0, "medium"), Stint(35, "medium"))
    # No planned stop: another dry compound.
    assert with_stop((Stint(0, "hard"),), 12, None, 10) == (Stint(0, "hard"), Stint(12, "medium"))
    # A later stop stays at least one lap after the moved one.
    assert with_stop(plan, 36, None, 10)[2].lap == 37


def test_rivals_and_candidate_laps() -> None:
    evaluator = PitWindowEvaluator(setup(), None, CONFIG)
    assert evaluator.rivals("d2") == ["d1", "d0"]
    assert evaluator.rivals("d0") == []
    assert evaluator.candidates() == list(range(11, 19))
    with pytest.raises(ValueError, match="mid-race"):
        PitWindowEvaluator(race(), None, CONFIG)


def test_undercut_window_is_stronger_at_a_small_gap() -> None:
    close = PitWindowEvaluator(setup(gap=0.6), None, CONFIG).undercut("d1", "d0")
    far = PitWindowEvaluator(setup(gap=4.5), None, CONFIG).undercut("d1", "d0")
    assert close.kind == UNDERCUT
    assert close.rival_plan_lap == 18
    # Undercut laps end before the rival's planned stop.
    assert [o.lap for o in close.options] == list(range(11, 18))
    assert max(o.p_gain for o in close.options) > max(o.p_gain for o in far.options)
    assert close.strongest is not None
    assert close.earliest is not None
    assert close.latest is not None
    assert close.earliest <= close.strongest <= close.latest
    best = close.best
    assert best is not None
    assert best.p_gain >= CONFIG.threshold
    for option in close.options:
        assert 0.0 <= option.p_gain <= 1.0
        assert 0.0 <= option.traffic_risk <= 1.0
        assert option.response_probability is None  # no response model


def test_response_model_weights_cover_and_stay() -> None:
    always = ResponseModel("rate", rate=1.0)
    never = ResponseModel("rate", rate=0.0)
    covered = PitWindowEvaluator(setup(gap=0.6), always, CONFIG).undercut_option("d1", "d0", 12)
    stayed = PitWindowEvaluator(setup(gap=0.6), never, CONFIG).undercut_option("d1", "d0", 12)
    assert covered.p_cover is not None
    assert covered.p_gain == pytest.approx(covered.p_cover)
    assert stayed.p_gain == pytest.approx(stayed.p_stay)
    assert covered.response_risk == pytest.approx(max(0.0, covered.p_stay - covered.p_cover))
    assert stayed.response_risk == 0.0


def test_common_random_numbers_make_runs_repeatable() -> None:
    first = PitWindowEvaluator(setup(), None, CONFIG).undercut("d1", "d0")
    second = PitWindowEvaluator(setup(), None, CONFIG).undercut("d1", "d0")
    assert first == second


def test_scenario_pads_strategies_without_extra_stops() -> None:
    evaluator = PitWindowEvaluator(setup(), None, CONFIG)
    plan = with_stop(evaluator.plan("d1"), 12, None, 10)
    out = evaluator.scenario("d1", "d0", plan, evaluator.plan("d0"), 20, laps=22, length=6)
    assert out.focus_lap == 12
    assert out.rival_lap == 18
    assert out.measured_lap == 20
    result = evaluator.run({"d1": plan}, 22, 6)
    assert (result.stops[:, evaluator.index("d1")] <= 1).all()
    assert result.laps_completed.max() < NEVER


def test_overcut_window() -> None:
    window = PitWindowEvaluator(setup(gap=0.6), None, CONFIG).overcut("d1", "d0")
    assert window.kind == OVERCUT
    # The rival's planned stop (lap 18) is not before the last candidate lap, so it
    # is assumed on the next lap, and the notes say so.
    assert window.rival_plan_lap == 11
    assert any("assumed on lap 11" in n for n in window.notes)
    assert [o.lap for o in window.options] == list(range(12, 19))
    assert all(o.response_probability is None for o in window.options)


def test_windows_cover_every_rival_in_range() -> None:
    windows = PitWindowEvaluator(setup(gap=0.6), None, CONFIG).windows("d2")
    assert [(w.rival, w.kind) for w in windows] == [
        ("d1", UNDERCUT),
        ("d1", OVERCUT),
        ("d0", UNDERCUT),
        ("d0", OVERCUT),
    ]


def test_one_evaluation_is_fast() -> None:
    evaluator = PitWindowEvaluator(setup(), None, WindowConfig(iterations=500))
    start = time.perf_counter()
    for lap in range(11, 19):
        evaluator.undercut_option("d1", "d0", lap, None, 24)
    assert time.perf_counter() - start < 5.0


def report(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "rate": {"brier": 0.25, "log_loss": 0.69},
        "gap_logistic": {"brier": 0.20},
        "evaluator_known": {
            "brier": 0.198,
            "log_loss": 0.58,
            "ece": 0.04,
            "ece_floor": 0.08,
            "confident": {"n": 50, "mean_prediction": 0.75, "observed": 0.70},
        },
        "evaluator_calibrated": {
            "brier": 0.26,
            "log_loss": 0.75,
            "ece": 0.16,
            "ece_floor": 0.09,
            "confident": {"n": 50, "mean_prediction": 0.72, "observed": 0.59},
        },
        "benchmark": {"seconds": 0.5},
    }
    base.update(overrides)
    return base


def test_targets_are_checked_one_by_one() -> None:
    targets = check_targets(report())
    for name in ("beats_rate", "near_gap_logistic", "ece", "confident"):
        assert targets[f"{name}/evaluator_known"]["met"]
        assert not targets[f"{name}/evaluator_calibrated"]["met"]
    assert targets["speed"]["met"]
    slow = check_targets(report(benchmark={"seconds": 3.0}))
    assert not slow["speed"]["met"]


def test_calibrated_error_is_judged_against_its_noise_floor() -> None:
    row = {**report()["evaluator_calibrated"], "ece": 0.105}
    assert check_targets(report(evaluator_calibrated=row))["ece/evaluator_calibrated"]["met"]
    known = {**report()["evaluator_known"], "ece": 0.06}
    assert not check_targets(report(evaluator_known=known))["ece/evaluator_known"]["met"]


def test_calibration_corrects_undercuts_but_not_overcuts() -> None:
    model = WindowCalibration(coef=[0.5, 0.5, -0.4], seasons=(2023, 2024))
    raw = PitWindowEvaluator(setup(gap=1.5), None, CONFIG)
    corrected = PitWindowEvaluator(setup(gap=1.5), None, CONFIG, model)
    before, after = raw.undercut("d1", "d0"), corrected.undercut("d1", "d0")
    assert [o.p_gain_raw for o in after.options] == [o.p_gain for o in before.options]
    expected = model.apply(
        np.array([o.p_gain_raw for o in after.options]), np.full(len(after.options), 1.5)
    )
    assert [o.p_gain for o in after.options] == pytest.approx(expected.tolist())
    # The correction never changes which lap is strongest.
    best = max(after.options, key=lambda o: (o.p_gain_raw, o.expected_gain_s))
    assert after.strongest in (best.lap, None)
    overcut = corrected.overcut("d1", "d0")
    assert all(o.p_gain == o.p_gain_raw for o in overcut.options)
    assert any("not corrected" in n for n in overcut.notes)


def test_cross_season_scoring_needs_two_seasons() -> None:
    with pytest.raises(ValueError, match="two seasons"):
        cross_season_scores(None, Path(), (2024,))  # type: ignore[arg-type]
