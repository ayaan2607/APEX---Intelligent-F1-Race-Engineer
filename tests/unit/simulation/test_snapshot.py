"""Race snapshots from feature rows, remaining plans and mid-race setups."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models.race_pace import CarPace, RacePace
from apex.simulation.engine import Stint, simulate
from apex.simulation.setup import Calibration
from apex.simulation.snapshot import (
    MIN_CLEAN_LAPS,
    OVERDUE_LAPS,
    CarState,
    future_stops,
    mid_race_setup,
    remaining_plan,
    snapshot_from_features,
)
from tests.unit.simulation.test_engine import curve, race

T0 = datetime(2025, 4, 20, 17, tzinfo=UTC)


def rows(lap: int = 11) -> pl.DataFrame:
    """Feature rows of lap ``lap`` (the race after ``lap - 1`` laps): 4 cars, one lapped."""
    cars: list[dict[str, Any]] = [
        {"driver_id": "a", "order": 1, "down": 0, "gap": None, "interval": None},
        {"driver_id": "b", "order": 2, "down": 0, "gap": 1500, "interval": 1500},
        {"driver_id": "c", "order": 3, "down": 0, "gap": 4000, "interval": 2500},
        {"driver_id": "d", "order": 4, "down": 1, "gap": None, "interval": None},
    ]
    return pl.DataFrame(
        [
            {
                "session_id": "2025-05-R",
                "circuit_id": "jeddah",
                "lap": lap,
                "driver_id": c["driver_id"],
                "order_at_line": c["order"],
                "laps_down_at_line": c["down"],
                "gap_to_leader_at_line_ms": c["gap"],
                "interval_to_ahead_at_line_ms": c["interval"],
                "compound": "hard" if c["driver_id"] == "c" else "medium",
                "tyre_age_laps": 10,
                "pit_stops": 0,
                "recent_median_lap_ms": 92_000,
                "track_status": "green",
                "track_temp_c": 40.0,
                "cutoff_utc": T0 + timedelta(minutes=lap),
            }
            for c in cars
        ]
    )


def test_snapshot_reads_order_gaps_and_tyres() -> None:
    snap = snapshot_from_features(rows(11), lap=10, total_laps=50)
    assert [c.driver_id for c in snap.cars] == ["a", "b", "c", "d"]
    assert snap.car("b").race_time_s == pytest.approx(1.5)
    assert snap.car("c").compound == "hard"
    assert snap.ahead_of("c") == snap.car("b")
    assert snap.ahead_of("a") is None
    assert snap.cutoff_utc == T0 + timedelta(minutes=11)
    lapped = snap.car("d")
    assert lapped.estimated_time
    assert lapped.race_time_s == pytest.approx(92.0)
    with pytest.raises(LookupError):
        snap.car("zz")
    with pytest.raises(LookupError):
        snapshot_from_features(rows(11), lap=20, total_laps=50)


def test_a_wet_tyre_before_lap_2_counts_for_the_compound_rule() -> None:
    history = rows(11).with_columns(
        compounds_used=pl.when(pl.col("driver_id") == "a")
        .then(pl.lit(["intermediate", "medium"]))
        .otherwise(pl.lit(["medium"]))
    )
    snap = snapshot_from_features(history, lap=10, total_laps=50)
    assert snap.car("a").compound_rule_met
    assert not snap.car("b").compound_rule_met


def car(compound: str = "medium", stops: int = 0, used: tuple[str, ...] = ()) -> CarState:
    return CarState("x", 3, 4.0, False, 0, compound, 10.0, stops, 1.0, used=used)


def test_remaining_plan_moves_overdue_stops_and_keeps_two_compounds() -> None:
    plan = (Stint(0, "medium"), Stint(15, "hard"), Stint(35, "hard"))
    assert remaining_plan(car(), plan, 10, 50) == (
        Stint(0, "medium"),
        Stint(15, "hard"),
        Stint(35, "hard"),
    )
    overdue = remaining_plan(car(), plan, 20, 50)
    assert overdue[1] == Stint(20 + OVERDUE_LAPS, "hard")
    # A car on hards that has not stopped takes another compound.
    assert remaining_plan(car("hard"), plan[:2], 10, 50)[1].compound == "medium"
    # One stop made: only the later stops are left.
    assert remaining_plan(car("hard", stops=1, used=("medium", "hard")), plan, 20, 50) == (
        Stint(0, "hard"),
        Stint(35, "hard"),
    )


def test_remaining_plan_fits_a_second_compound_the_rule_still_needs() -> None:
    plan = (Stint(0, "medium"), Stint(15, "hard"), Stint(35, "hard"))
    # Stopped early from mediums to mediums: the last planned stop takes a new compound.
    early = car("medium", stops=1, used=("medium",))
    assert remaining_plan(early, plan, 10, 50) == (Stint(0, "medium"), Stint(35, "hard"))
    # The stop left would fit the same compound again: it takes another.
    hards = car("hard", stops=1, used=("hard",))
    assert remaining_plan(hards, plan, 20, 50) == (Stint(0, "hard"), Stint(35, "medium"))
    # No stop left in the plan: one is added at the plan's last stop lap ...
    two = car("medium", stops=2, used=("medium",))
    assert remaining_plan(two, plan, 10, 50) == (Stint(0, "medium"), Stint(35, "hard"))
    # ... or a few laps on when that lap has passed.
    assert remaining_plan(two, plan, 40, 50) == (
        Stint(0, "medium"),
        Stint(40 + OVERDUE_LAPS, "hard"),
    )
    # Too late to stop: nothing is invented.
    assert remaining_plan(two, plan, 49, 50) == (Stint(0, "medium"),)
    # A wet tyre lifts the rule.
    wet = car("medium", stops=2, used=("intermediate", "medium"))
    assert remaining_plan(wet, plan, 10, 50) == (Stint(0, "medium"),)


def test_future_stops_reads_the_real_strategy() -> None:
    strategies = pl.DataFrame(
        {
            "event_id": ["2025-05"] * 3,
            "driver_id": ["x"] * 3,
            "stop": [0, 1, 2],
            "lap": [0, 18, 40],
            "compound": ["medium", "hard", "intermediate"],
        }
    )
    assert future_stops(strategies, "2025-05", car(), 10, 50) == (
        Stint(0, "medium"),
        Stint(18, "hard"),
        Stint(40, "hard"),  # unknown/wet compound: the previous one
    )
    assert future_stops(strategies, "2025-05", car("hard", stops=1), 20, 50) == (
        Stint(0, "hard"),
        Stint(40, "hard"),
    )


class _Pit:
    def pit_loss(self, circuit_id: str, neutralised: bool, kind: str | None = None) -> Any:
        from apex.models.protocols import PitLossEstimate

        mean = 13.0 if neutralised else 22.0
        return PitLossEstimate(mean, {0.8: (mean - 2, mean + 5)}, True)


class _Hazard:
    def remaining_laps_hazard(self, *args: Any, **kwargs: Any) -> Any:  # pragma: no cover
        raise NotImplementedError


def _pace() -> RacePace:
    class _Tyre:
        def relative(self, frame: pl.DataFrame) -> np.ndarray:
            return np.asarray(0.05 * frame["age"].to_numpy() - 0.06 * frame["lap"].to_numpy())

    return RacePace(_Tyre(), 3, 0.3, {})  # type: ignore[arg-type]


def calibration() -> Calibration:
    return Calibration(
        base_ratio=1.0,
        lap1_ratio=1.05,
        lap_noise_s=0.3,
        ref_age=10.0,
        ref_lap=30.0,
        lap1_gaps_s=[0.0, 1.0],
        sc_durations=[3],
        vsc_durations=[2],
        retire_per_lap=0.0,
        race_laps={},
        strategies={},
        default_strategy=[(0.0, "medium"), (0.5, "hard")],
    )


def test_mid_race_setup_shrinks_sparse_pace_and_simulates(monkeypatch: pytest.MonkeyPatch) -> None:
    import apex.simulation.snapshot as snapshot_module

    monkeypatch.setattr(
        snapshot_module,
        "hazard_arrays",
        lambda hazard, circuit, laps: ((0.0,) * (laps + 1),) * 2 + ((1.0,) * (laps + 1),),
    )
    snap = snapshot_from_features(rows(11), lap=10, total_laps=30)
    pace = {
        "a": CarPace(91.0, 10),
        "b": CarPace(92.0, 10),
        "c": CarPace(92.0, 1),  # too few clean laps
        "d": CarPace(95.0, 3),  # few laps: shrunk halfway
    }
    plans = {"a": (Stint(0, "medium"), Stint(15, "hard"))}
    setup = mid_race_setup(
        snap,
        _pace(),
        pace,
        plans,
        calibration(),
        _Pit(),
        _Hazard(),  # type: ignore[arg-type]
        curve(),
        race().start,
        horizon=20,
        stop_spread=(-0.7, 2.7),
    )
    assert setup.laps == 20
    assert setup.state is not None
    assert setup.state.lap == 10
    assert (setup.pit_low_s, setup.pit_high_s) == pytest.approx((21.3, 24.7))
    by_driver = {c.driver_id: c for c in setup.cars}
    base = setup.base_lap_s
    assert base == pytest.approx(92.0)  # median of the usable estimates (a, b, d)
    assert by_driver["c"].pace_pct == 0.0
    assert by_driver["c"].pace_sd_pct == pytest.approx(2 * by_driver["a"].pace_sd_pct)
    weight = 3 / (3 + 3.0)
    assert by_driver["d"].pace_pct == pytest.approx(weight * 100 * (95.0 / base - 1))
    assert MIN_CLEAN_LAPS == 3
    assert any("c: too few clean laps" in n for n in setup.notes)
    assert by_driver["b"].strategy == (Stint(0, "medium"),)  # no plan: no further stop
    assert setup.tyre_table is not None
    assert set(setup.tyre_table) == {"soft", "medium", "hard"}
    result = simulate(setup, iterations=20, seed=4)
    assert result.position.shape == (20, 4)


def test_a_car_in_the_pit_lane_gets_its_stop_counted() -> None:
    before = rows(10).with_columns(label_is_pit_in_lap=pl.col("driver_id") == "b")
    now = rows(11).with_columns(label_is_pit_in_lap=pl.lit(False))
    both = pl.concat([before, now])
    snap = snapshot_from_features(both, lap=10, total_laps=50)
    stopped, other = snap.car("b"), snap.car("a")
    assert stopped.in_pit
    assert (stopped.compound, stopped.tyre_age, stopped.stops) == ("hard", 1.0, 1)
    assert stopped.compound_rule_met
    assert any("b: in the pits; hard tyres assumed" in n for n in snap.notes)
    assert not other.in_pit
    assert not other.compound_rule_met
    # With hindsight, or for the team's own car, the compound is known.
    known = snapshot_from_features(both, lap=10, total_laps=50, fitted={"b": "soft"})
    assert known.car("b").compound == "soft"
    assert known.notes == ()


def test_an_unknown_stop_count_is_an_assumption_not_zero() -> None:
    earlier = rows(5)
    now = rows(11).with_columns(
        compound=pl.when(pl.col("driver_id") == "b")
        .then(pl.lit("hard"))
        .otherwise(pl.col("compound")),
        pit_stops=pl.when(pl.col("driver_id").is_in(["a", "b"]))
        .then(None)
        .otherwise(pl.col("pit_stops")),
    )
    snap = snapshot_from_features(pl.concat([earlier, now]), lap=10, total_laps=50)
    # b has run mediums and hards, so it stopped at least once.
    assert snap.car("b").stops == 1
    assert snap.car("a").stops == 0
    assert "b: stop count unknown; 1 assumed from the compounds used" in snap.notes
    assert "a: stop count unknown; 0 assumed from the compounds used" in snap.notes
    assert not any(n.startswith("c:") for n in snap.notes)


def test_a_tie_in_track_status_goes_to_the_latest_cars() -> None:
    """Spa 2026, lap 20: half the cars crossed the line before the VSC ended, half after."""
    tied = rows(11).with_columns(track_status=pl.Series(["vsc", "vsc", "green", "green"]))
    found = {snapshot_from_features(tied, 10, 50).track_status for _ in range(50)}
    assert found == {"green"}


def test_the_switch_passes_on_that_a_safety_car_just_came_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import apex.simulation.snapshot as snapshot_module

    monkeypatch.setattr(
        snapshot_module,
        "hazard_arrays",
        lambda hazard, circuit, laps: ((0.0,) * (laps + 1),) * 2 + ((1.0,) * (laps + 1),),
    )
    snap = snapshot_from_features(rows(11), lap=10, total_laps=30)
    assert not snap.neutral_first  # at the end of a lap, the lap it came out on is over

    def marked(status: str, first: bool) -> bool:
        setup = mid_race_setup(
            replace(snap, track_status=status, neutral_first=first),
            _pace(),
            {},
            {},
            calibration(),
            _Pit(),
            _Hazard(),  # type: ignore[arg-type]
            curve(),
            race().start,
        )
        assert setup.state is not None
        return setup.state.neutral_first

    monkeypatch.setattr(snapshot_module, "NEUTRAL_FIRST", False)
    assert not marked("safety_car", True)
    monkeypatch.setattr(snapshot_module, "NEUTRAL_FIRST", True)
    assert marked("safety_car", True)
    assert marked("vsc", True)
    assert not marked("safety_car", False)
    assert not marked("green", True)
