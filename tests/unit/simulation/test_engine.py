"""Race engine: reproducibility, deterministic mode and the race mechanics."""

from __future__ import annotations

import time
from dataclasses import replace

import numpy as np
import pytest

from apex.models.protocols import PassCurve
from apex.models.start import StartModel
from apex.simulation.engine import (
    CarSetup,
    RaceSetup,
    Stint,
    pass_probability,
    simulate,
    stints,
    summarise,
)

LAPS = 30
ONE_STOP = (Stint(0, "medium"), Stint(15, "hard"))


def curve(constant: float = -3.0) -> PassCurve:
    return PassCurve(
        constant=constant,
        circuit=0.0,
        gap=-1.0,
        drs=1.0,
        pace_diff=-2.0,
        tyre_diff=-1.0,
        close=0.5,
        drs_gap_s=1.0,
        close_gap_s=0.5,
        clip_s=2.0,
        drs_from_lap=3,
        restart_laps=2,
        max_gap_s=1.5,
    )


def race(
    cars: int = 6,
    pace: tuple[float, ...] | None = None,
    hazard: float = 0.0,
    sc_share: float = 1.0,
    retire: float = 0.0,
    laps: int = LAPS,
    strategy: tuple[Stint, ...] = ONE_STOP,
) -> RaceSetup:
    paces = pace if pace is not None else tuple(0.1 * k for k in range(cars))
    return RaceSetup(
        event_id="2025-01",
        circuit_id="test",
        laps=laps,
        base_lap_s=90.0,
        lap1_s=95.0,
        cars=tuple(
            CarSetup(f"d{k}", k + 1, paces[k], 0.2, float(k + 1), strategy) for k in range(cars)
        ),
        compound_offset={"soft": -0.6, "medium": 0.0, "hard": 0.4},
        wear={"soft": 0.12, "medium": 0.07, "hard": 0.04},
        wear_sd={"soft": 0.02, "medium": 0.01, "hard": 0.01},
        fuel_s=-0.06,
        ref_age=10.0,
        ref_lap=15.0,
        lap_noise_s=0.3,
        pit_loss_s=22.0,
        pit_low_s=20.5,
        pit_high_s=25.0,
        pit_neutral_factor=0.55,
        hazard_green=(0.0,) + (hazard,) * laps,
        hazard_restart=(0.0,) + (hazard,) * laps,
        sc_share=(0.0,) + (sc_share,) * laps,
        sc_durations=(3,),
        vsc_durations=(2,),
        pass_curve=curve(),
        start=StartModel("latent", spread=1.0, slope=1.0, weight=0.1, retire_lap1=0.0),
        lap1_gaps_s=tuple(0.8 * k for k in range(cars)),
        retire_per_lap=retire,
    )


def test_same_seed_gives_identical_results() -> None:
    a = simulate(race(), iterations=200, seed=11)
    b = simulate(race(), iterations=200, seed=11)
    np.testing.assert_array_equal(a.position, b.position)
    np.testing.assert_array_equal(a.finish_time_s, b.finish_time_s)
    c = simulate(race(), iterations=200, seed=12)
    assert not np.array_equal(a.finish_time_s, c.finish_time_s)


def test_result_shapes_and_positions_are_permutations() -> None:
    result = simulate(race(cars=8), iterations=50, seed=1)
    assert result.position.shape == (50, 8)
    for row in result.position:
        assert sorted(row.tolist()) == list(range(1, 9))


def test_deterministic_mode_is_one_noise_free_run() -> None:
    result = simulate(race(hazard=0.5, retire=0.1), iterations=500, seed=3, deterministic=True)
    assert result.position.shape == (1, 6)
    assert result.deterministic
    assert result.sc_count[0] == 0
    assert result.vsc_count[0] == 0
    assert np.isfinite(result.finish_time_s).all()
    again = simulate(race(), iterations=1, seed=99, deterministic=True)
    np.testing.assert_array_equal(result.position, again.position)


def test_faster_car_finishes_ahead_more_often() -> None:
    pace = (1.0, 0.0, 0.5, 0.5, 0.5, 0.5)  # d1 is 1 % faster than d0, behind it on the grid
    result = simulate(race(pace=pace), iterations=400, seed=5)
    assert np.mean(result.position[:, 1] < result.position[:, 0]) > 0.8


def test_pit_stops_follow_the_plan() -> None:
    two_stop = (Stint(0, "soft"), Stint(10, "medium"), Stint(20, "hard"))
    setup = race().with_strategies({"d0": two_stop, "d1": (Stint(0, "hard"),)})
    result = simulate(setup, iterations=50, seed=2)
    assert (result.stops[:, 0] == 2).all()
    assert (result.stops[:, 1] == 0).all()
    assert (result.stops[:, 2:] == 1).all()


def test_a_stop_costs_about_the_pit_loss() -> None:
    no_stop = race(strategy=(Stint(0, "hard"),), laps=12)
    stop = no_stop.with_strategies({"d0": (Stint(0, "hard"), Stint(6, "hard"))})
    base = simulate(replace(no_stop, cars=no_stop.cars[:1]), iterations=200, seed=4)
    pitted = simulate(replace(stop, cars=stop.cars[:1]), iterations=200, seed=4)
    lost = np.median(pitted.finish_time_s[:, 0] - base.finish_time_s[:, 0])
    # Pit loss minus the fresher tyre's gain over the remaining laps.
    assert 20.0 < lost < 23.0


def test_no_hazard_means_no_neutralisations() -> None:
    result = simulate(race(hazard=0.0), iterations=200, seed=6)
    assert result.sc_count.sum() == 0
    assert result.vsc_count.sum() == 0


def test_certain_hazard_deploys_on_lap_one_and_compresses_the_field() -> None:
    setup = race(hazard=1.0, sc_share=1.0)
    result = simulate(setup, iterations=100, seed=8)
    assert (result.sc_count >= 1).all()
    green = simulate(race(hazard=0.0), iterations=100, seed=8)
    spread = np.ptp(np.where(np.isfinite(result.finish_time_s), result.finish_time_s, np.nan), 1)
    green_spread = np.ptp(green.finish_time_s, axis=1)
    assert np.nanmedian(spread) < np.median(green_spread)


def test_vsc_is_counted_separately() -> None:
    result = simulate(race(hazard=0.05, sc_share=0.0), iterations=200, seed=9)
    assert result.sc_count.sum() == 0
    assert result.vsc_count.sum() > 0


def test_retirements_are_classified_last() -> None:
    result = simulate(race(retire=0.05), iterations=200, seed=10)
    dnf = ~np.isfinite(result.finish_time_s)
    assert dnf.any()
    for row in range(200):
        finishers = result.position[row][~dnf[row]]
        if dnf[row].any() and finishers.size:
            assert finishers.max() < result.position[row][dnf[row]].min()


def test_common_random_numbers_isolate_a_strategy_change() -> None:
    setup = race()
    other = setup.with_strategies({"d5": (Stint(0, "medium"), Stint(12, "hard"))})
    a = simulate(setup, iterations=100, seed=21)
    b = simulate(other, iterations=100, seed=21)
    # Cars far ahead of d5 keep their race times exactly (same draws, no interaction).
    assert np.mean(a.finish_time_s[:, 0] == b.finish_time_s[:, 0]) > 0.5


def test_stop_jitter_moves_stops_only_when_set() -> None:
    fixed = simulate(race(), iterations=100, seed=13)
    moved = simulate(replace(race(), stop_sd_laps=3.0), iterations=100, seed=13)
    assert (fixed.stops == 1).all()
    assert (moved.stops == 1).all()
    assert not np.array_equal(fixed.finish_time_s, moved.finish_time_s)


def test_sc_pit_window_brings_stops_forward() -> None:
    setup = replace(race(hazard=1.0, sc_share=1.0), sc_pit_window=20)
    result = simulate(setup, iterations=50, seed=14)
    assert (result.stops[np.isfinite(result.finish_time_s)] == 1).all()


def test_pass_probability_rises_with_pace_advantage_and_drs() -> None:
    gap = np.array([0.8, 0.8])
    since = np.array([999, 999])
    slow, fast = pass_probability(curve(), gap, 10, since, np.array([0.5, -0.5]), np.zeros(2))
    assert fast > slow
    no_drs = pass_probability(curve(), gap, 10, np.array([1, 1]), np.zeros(2), np.zeros(2))
    drs = pass_probability(curve(), gap, 10, since, np.zeros(2), np.zeros(2))
    assert (drs > no_drs).all()


def test_summary_and_stints_helpers() -> None:
    result = simulate(race(), iterations=100, seed=15)
    rows = summarise(result)
    assert len(rows) == 6
    assert [r["mean_position"] for r in rows] == sorted(r["mean_position"] for r in rows)
    assert sum(float(r["win"]) for r in rows) == pytest.approx(1.0)
    assert stints([(0, "medium"), (24, "hard")]) == (Stint(0, "medium"), Stint(24, "hard"))


def test_benchmark_is_fast() -> None:
    setup = race(cars=20, laps=60, hazard=0.02, retire=0.002)
    simulate(setup, iterations=50, seed=1)  # warm-up
    started = time.perf_counter()
    simulate(setup, iterations=2000, seed=1)
    # Target 5 s; a loose bound so slow CI machines do not fail spuriously.
    assert time.perf_counter() - started < 15.0


def test_a_stop_under_a_vsc_costs_its_own_share() -> None:
    from apex.simulation.engine import GREEN, VSC

    schedule = tuple(VSC if lap == 10 else GREEN for lap in range(LAPS + 1))
    plan = (Stint(0, "medium"), Stint(10, "hard"))
    base = replace(race(cars=1, strategy=plan), neutral_schedule=schedule)
    same = simulate(base, iterations=1, seed=1, deterministic=True)
    vsc = simulate(replace(base, pit_vsc_factor=1.0), iterations=1, seed=1, deterministic=True)
    gained = float(vsc.finish_time_s[0, 0] - same.finish_time_s[0, 0])
    assert gained == pytest.approx(22.0 * (1.0 - 0.55))
    assert base.neutral_pit_factor(VSC) == 0.55
    assert replace(base, pit_vsc_factor=0.9).neutral_pit_factor(VSC) == 0.9
