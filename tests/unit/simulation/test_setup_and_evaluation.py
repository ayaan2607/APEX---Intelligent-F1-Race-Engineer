"""Setup builder, calibration helpers, reproduction metrics and race-data helpers."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models import race_data as rd
from apex.models.protocols import (
    CompoundPrior,
    DeploymentProbability,
    DriverPaceInputs,
    DriverPacePrior,
    HazardQuery,
    Interval,
    PitLossEstimate,
    WeekendPriors,
)
from apex.models.start import StartModel
from apex.simulation.engine import Stint, simulate
from apex.simulation.evaluation import (
    actual_plans,
    actual_positions,
    choose_spread,
    position_spread,
    race_metrics,
    randomised_pit,
)
from apex.simulation.runs import setup_document
from apex.simulation.setup import (
    Calibration,
    build_setup,
    common_strategies,
    hazard_arrays,
    plan_for,
)
from tests.unit.simulation.test_engine import curve


class FakeHazard:
    def deployment(self, query: HazardQuery) -> DeploymentProbability:
        base = 0.08 if query.lap == 1 else 0.02
        if query.laps_since_neutral <= 2:
            base *= 2
        return DeploymentProbability(base, 0.6 * base, 0.4 * base)


class FakePit:
    def pit_loss(
        self, circuit_id: str, neutralised: bool, kind: str | None = None
    ) -> PitLossEstimate:
        mean = 12.0 if neutralised else 22.0
        return PitLossEstimate(mean, {0.8: (mean - 1.5, mean + 3.0)}, True)


def interval(estimate: float, half: float) -> Interval:
    return Interval(
        estimate, estimate - half, estimate + half, estimate - 2 * half, estimate + 2 * half
    )


def priors() -> WeekendPriors:
    drivers = tuple(
        DriverPacePrior(
            f"d{k}",
            interval(0.2 * k - 0.4, 0.5),
            DriverPaceInputs(f"d{k}", 0.1 * k, None, None, 0),
        )
        for k in range(4)
    )
    compounds = tuple(
        CompoundPrior(c, interval(w, 0.03), o, None, 0)
        for c, w, o in (("soft", 0.1, -0.5), ("medium", 0.06, 0.0), ("hard", 0.04, 0.4))
    )
    return WeekendPriors("2025-03", "test", drivers, compounds)


def calibration() -> Calibration:
    return Calibration(
        base_ratio=1.08,
        lap1_ratio=1.03,
        lap_noise_s=0.25,
        ref_age=12.0,
        ref_lap=30.0,
        lap1_gaps_s=[0.0, 1.0, 2.0, 2.8],
        sc_durations=[3, 4],
        vsc_durations=[1, 2],
        retire_per_lap=0.002,
        race_laps={"test": 40},
        strategies={"test": [(0.0, "medium"), (0.45, "hard")]},
        default_strategy=[(0.0, "medium"), (0.4, "hard")],
    )


def test_plan_for_turns_fractions_into_ordered_laps() -> None:
    plan = plan_for([(0.0, "soft"), (0.3, "medium"), (0.3, "hard")], 50)
    assert plan == (Stint(0, "soft"), Stint(15, "medium"), Stint(16, "hard"))
    late = plan_for([(0.0, "medium"), (1.2, "hard")], 50)
    assert late[-1].lap == 49


def test_hazard_arrays_cover_every_lap() -> None:
    green, restart, share = hazard_arrays(FakeHazard(), "test", 10)
    assert len(green) == len(restart) == len(share) == 11
    assert green[1] == pytest.approx(0.08)
    assert green[5] == pytest.approx(0.02)
    assert restart[5] == pytest.approx(0.04)
    assert share[3] == pytest.approx(0.6)


def test_build_setup_maps_priors_and_models() -> None:
    plan = (Stint(0, "medium"), Stint(18, "hard"))
    grid = {"d0": 2, "d1": 1, "d2": 3, "d3": 4, "unknown": 5}
    strategies = {d: plan for d in ("d0", "d1", "d2", "d3")}
    setup = build_setup(
        priors(),
        grid,
        {"d0": 1.0},
        strategies,
        40,
        80.0,
        calibration(),
        FakePit(),
        FakeHazard(),
        curve(),
        StartModel("grid"),
        -0.06,
    )
    assert [c.driver_id for c in setup.cars] == ["d1", "d0", "d2", "d3"]  # grid order
    assert setup.base_lap_s == pytest.approx(80.0 * 1.08)
    assert setup.cars[1].pace_sd_pct == pytest.approx(0.5 / 1.2816)
    assert setup.cars[0].form_rank == 1.0  # missing form falls back to the grid slot
    assert setup.pit_neutral_factor == pytest.approx(12.0 / 22.0)
    assert setup.wear["soft"] == pytest.approx(0.1)
    result = simulate(setup, iterations=20, seed=1)
    assert result.position.shape == (20, 4)
    document = setup_document(setup)
    assert document["start"]["kind"] == "grid"
    assert document["cars"][0]["strategy"][1] == {"lap": 18, "compound": "hard"}


def test_common_strategies_finds_the_modal_plan() -> None:
    rows, results = [], []
    for d in range(6):
        stop = 20 + d
        sequence = ("medium", "hard") if d < 4 else ("soft", "hard")
        rows += [
            {
                "event_id": "2024-01",
                "driver_id": f"d{d}",
                "stop": 0,
                "lap": 0,
                "compound": sequence[0],
            },
            {
                "event_id": "2024-01",
                "driver_id": f"d{d}",
                "stop": 1,
                "lap": stop,
                "compound": sequence[1],
            },
        ]
        results.append(
            {
                "event_id": "2024-01",
                "driver_id": f"d{d}",
                "circuit_id": "test",
                "race_laps": 50,
                "dnf": False,
                "position": d + 1,
            }
        )
    plans, default, spread = common_strategies(pl.DataFrame(rows), pl.DataFrame(results))
    assert plans["test"] == [(0.0, "medium"), (pytest.approx(0.43), "hard")]
    assert default[0] == (0.0, "medium")
    assert 0.0 < spread < 0.05


def test_randomised_pit_is_uniform_for_a_calibrated_forecast() -> None:
    rng = np.random.default_rng(0)
    samples = rng.permuted(np.tile(np.arange(1, 11), (4000, 1)), axis=1)
    actual = np.arange(1, 11)
    u = np.concatenate([randomised_pit(samples, actual, rng) for _ in range(200)])
    assert np.mean((u >= 0.1) & (u <= 0.9)) == pytest.approx(0.8, abs=0.02)


def test_race_metrics_reward_a_correct_forecast() -> None:
    actual = np.arange(1, 6)
    perfect = np.tile(actual, (100, 1))
    wrong = np.tile(actual[::-1], (100, 1))
    good, bad = race_metrics(perfect, actual), race_metrics(wrong, actual)
    assert good["rps"] == pytest.approx(0.0)
    assert bad["rps"] > good["rps"]
    assert good["abs"].sum() == 0
    assert good["rank"] == pytest.approx(1.0)
    assert good["brier_win"].sum() == pytest.approx(0.0)


def test_actual_positions_rank_retirements_by_laps() -> None:
    results = pl.DataFrame(
        {
            "event_id": ["e"] * 4,
            "driver_id": ["a", "b", "c", "d"],
            "position": [2, 1, None, None],
            "laps": [50, 50, 10, 30],
        }
    )
    positions = actual_positions(results, "e", ["a", "b", "c", "d", "x"])
    assert positions.tolist() == [2, 1, 4, 3, 5]


def test_actual_plans_keep_known_compounds_and_order() -> None:
    strategies = pl.DataFrame(
        {
            "event_id": ["e"] * 4,
            "driver_id": ["a", "a", "a", "b"],
            "stop": [0, 1, 2, 0],
            "lap": [0, 20, 20, 0],
            "compound": ["medium", None, "hard", "intermediate"],
        }
    )
    plans = actual_plans(strategies, "e")
    assert plans["a"] == (Stint(0, "medium"), Stint(20, "medium"))
    assert plans["b"] == (Stint(0, "medium"),)


def test_position_spread_per_grid_slot() -> None:
    rows = [
        {"event_id": f"e{r}", "driver_id": f"d{g}", "grid": g, "position": g + (r % 3) - 1}
        for r in range(12)
        for g in range(1, 4)
    ]
    frame = pl.DataFrame(rows)
    spread = position_spread(frame.drop("grid"), frame.drop("position"))
    assert spread[1] == pytest.approx(np.std([-1, 0, 1] * 4))


def test_race_data_helpers() -> None:
    features = pl.DataFrame(
        {
            "session_id": ["2025-01-R"] * 3 + ["2025-01-S"],
            "session_type": ["R", "R", "R", "S"],
            "lap": [2, 2, 3, 2],
            "driver_id": ["a", "b", "a", "a"],
            "order_at_line": [1, 2, 1, 1],
            "gap_to_leader_at_line_ms": [0, 1500, 0, 0],
        }
    )
    lap1 = rd.lap_one(features)
    assert lap1["lap1_gap_s"].to_list() == [0.0, 1.5]
    results = pl.DataFrame({"dnf": [False, True, True, False], "laps": [50, 0, 25, 50]})
    rates = rd.retirement_rates(results)
    assert rates["lap_1"] == pytest.approx(0.25)
    assert rates["per_lap"] == pytest.approx(1 / 126)
    assert rd.points(np.array([1, 10, 11, 0])).tolist() == [25, 1, 0, 0]
    hazard = pl.DataFrame(
        {
            "session_id": ["s"] * 6,
            "lap": [1, 2, 3, 4, 5, 6],
            "at_risk": [True, True, False, False, True, True],
            "event": [None, "SC", None, None, None, None],
        }
    )
    periods = rd.neutral_periods(hazard)
    assert periods.to_dicts() == [{"session_id": "s", "lap": 2, "event": "SC", "laps": 2}]


def test_spread_is_chosen_by_mean_rps_over_the_held_out_seasons() -> None:
    def row(rps: float) -> dict[str, float]:
        return {"rps": rps, "mae": 2.5, "coverage_0.5": 0.5, "coverage_0.8": 0.8}

    # The best factor of the last season alone (0.25) is not the best on average.
    result = choose_spread(
        {
            "0.25": {"2023": row(0.111), "2024": row(0.0938)},
            "0.5": {"2023": row(0.109), "2024": row(0.0940)},
        }
    )
    assert result["chosen"] == 0.5
    assert result["scores"]["0.5"]["rps"] == pytest.approx(0.1015)
    assert set(result["seasons"]["0.25"]) == {"2023", "2024"}
