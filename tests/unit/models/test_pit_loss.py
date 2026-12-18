"""Pit-loss measurement and model."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import polars as pl
import pytest

from apex.models.pit_loss import (
    PitLossModel,
    evaluate_pit_loss,
    pit_metrics,
    stop_losses,
    weighted_median,
)

IN_LAP = 5.0
OUT_LAP = 18.0


def _race(
    session_id: str,
    circuit_id: str,
    *,
    drivers: int = 8,
    laps: int = 30,
    stops: dict[int, int] | None = None,
    neutral_laps: tuple[int, ...] = (),
    pace: dict[int, float] | None = None,
    extra: float = 0.0,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Lap times of 90 s (+ car pace offset); stopping cars lose IN_LAP + OUT_LAP + extra."""
    stops = stops or {}
    pace = pace or {}
    season = int(session_id[:4])
    lap_rows, pit_rows = [], []
    for d in range(drivers):
        for lap in range(1, laps + 1):
            y = 90.0 + pace.get(d, 0.0)
            if lap in neutral_laps:
                y = 130.0
            if stops.get(d) == lap:
                y += IN_LAP + extra / 2
            if stops.get(d) == lap - 1:
                y += OUT_LAP + extra / 2
            lap_rows.append(
                {
                    "session_id": session_id,
                    "circuit_id": circuit_id,
                    "season": season,
                    "driver_id": f"d{d}",
                    "lap": lap,
                    "y": y,
                }
            )
        if d in stops:
            pit_rows.append(
                {
                    "session_id": session_id,
                    "circuit_id": circuit_id,
                    "season": season,
                    "driver_id": f"d{d}",
                    "lap": stops[d],
                    "lane_s": 20.0,
                    "stationary_s": None,
                }
            )
    return lap_rows, pit_rows


def _frames(
    *races: tuple[list[dict[str, object]], list[dict[str, object]]],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    laps = pl.DataFrame([r for race in races for r in race[0]])
    pits = pl.DataFrame(
        [r for race in races for r in race[1]],
        schema={
            "session_id": pl.String,
            "circuit_id": pl.String,
            "season": pl.Int64,
            "driver_id": pl.String,
            "lap": pl.Int64,
            "lane_s": pl.Float64,
            "stationary_s": pl.Float64,
        },
    )
    return laps, pits


def test_loss_is_measured_against_the_field_and_the_cars_own_pace() -> None:
    laps, pits = _frames(_race("2024-01-R", "alpha", stops={0: 12, 1: 15}, pace={1: 0.6}))
    stops, excluded = stop_losses(laps, pits)
    assert stops.height == 2
    assert np.allclose(stops["loss"].to_numpy(), IN_LAP + OUT_LAP)
    assert set(stops["condition"]) == {"green"}
    assert sum(excluded.values()) == 0


def test_stops_under_neutralisation_are_compared_with_the_slow_field() -> None:
    laps, pits = _frames(
        _race("2024-01-R", "alpha", stops={0: 12, 1: 20}, neutral_laps=(12, 13, 14))
    )
    stops, _ = stop_losses(laps, pits)
    by_driver = dict(zip(stops["driver_id"], stops["condition"], strict=True))
    assert by_driver == {"d0": "neutralised", "d1": "green"}
    # Lap 12 and 13 of the field are slow too, so the loss is the same pit time.
    assert np.allclose(stops["loss"].to_numpy(), IN_LAP + OUT_LAP)


def test_unusable_stops_are_counted_not_measured() -> None:
    race = _race("2024-01-R", "alpha", stops={0: 1, 1: 12, 2: 30})
    laps, pits = _frames(race)
    pits = pits.with_columns(
        lane_s=pl.when(pl.col("driver_id") == "d1").then(80.0).otherwise(pl.col("lane_s"))
    )
    stops, excluded = stop_losses(laps, pits)
    assert stops.height == 0
    assert excluded["lap_1"] == 1
    assert excluded["long_lane_time"] == 1
    assert excluded["missing_lap_time"] == 1


def test_weighted_median() -> None:
    values = pl.Series([1.0, 2.0, 10.0])
    assert weighted_median(values, pl.Series([1.0, 1.0, 1.0])) == 2.0
    assert weighted_median(values, pl.Series([1.0, 1.0, 5.0])) == 10.0


def _stops(seed: int = 0) -> pl.DataFrame:
    """Synthetic measured stops: circuit alpha loses 20 s, beta 26 s; noise 1 s."""
    rng = np.random.default_rng(seed)
    rows = []
    for season in (2021, 2022, 2023, 2024):
        for circuit, level in (("alpha", 20.0), ("beta", 26.0)):
            for race in range(2):
                session = f"{season}-{race}{circuit[0]}-R"
                for d in range(10):
                    neutral = d < 2
                    loss = level * (0.6 if neutral else 1.0) + rng.normal(0, 1.0)
                    rows.append(
                        {
                            "session_id": session,
                            "circuit_id": circuit,
                            "season": season,
                            "driver_id": f"d{d}",
                            "lap": 10 + d,
                            "condition": "neutralised" if neutral else "green",
                            "loss": loss,
                        }
                    )
    return pl.DataFrame(rows)


def test_circuit_model_learns_levels_and_the_neutralised_factor() -> None:
    stops = _stops()
    model = PitLossModel(kind="circuit")
    model.fit(stops)
    assert model.circuits["alpha"] == pytest.approx(20.0, abs=0.7)
    assert model.circuits["beta"] == pytest.approx(26.0, abs=0.7)
    assert model.neutral_factor == pytest.approx(0.6, abs=0.05)
    estimate = model.pit_loss("beta", neutralised=False)
    assert estimate.circuit_known
    low, high = estimate.intervals[0.8]
    assert low < estimate.mean_s < high
    unknown = model.pit_loss("gamma", neutralised=True)
    assert not unknown.circuit_known
    assert unknown.mean_s == pytest.approx(model.global_green * model.neutral_factor)


def test_one_odd_race_does_not_move_the_circuit_estimate() -> None:
    stops = _stops()
    odd = stops.with_columns(
        loss=pl.when(pl.col("session_id") == "2024-0a-R")
        .then(pl.col("loss") + 15.0)
        .otherwise(pl.col("loss"))
    )
    model = PitLossModel(kind="circuit", recency=1.0)
    model.fit(odd)
    assert model.circuits["alpha"] == pytest.approx(20.0, abs=0.8)


def test_circuit_model_beats_global_and_intervals_cover() -> None:
    stops = _stops()
    report = evaluate_pit_loss(stops, (2024,), {"kind": "circuit"})
    baseline = evaluate_pit_loss(stops, (2024,), {"kind": "global"})
    overall = next(r for r in report["forward"] if r["group"] == "green")
    flat = next(r for r in baseline["forward"] if r["group"] == "green")
    assert overall["mae"] < flat["mae"]
    loso = next(r for r in report["leave_one_season_out"] if r["group"] == "all")
    assert loso["coverage_0.95"] > 0.85


def test_round_trip_and_unknown_kind() -> None:
    model = PitLossModel(kind="circuit")
    model.fit(_stops())
    again = PitLossModel.from_dict(model.to_dict())
    assert again.pit_loss("alpha", False) == model.pit_loss("alpha", False)
    with pytest.raises(ValueError, match="unknown pit-loss model"):
        PitLossModel(kind="neural")


def test_metrics_flag_unseen_circuits() -> None:
    model = PitLossModel(kind="circuit")
    stops = _stops()
    model.fit(stops.filter(pl.col("circuit_id") == "alpha"))
    rows = pit_metrics(model.score(stops), ["alpha"])
    groups = {r["group"]: r for r in rows}
    assert groups["unseen_circuit"]["n"] == stops.filter(pl.col("circuit_id") == "beta").height
    assert groups["unseen_circuit"]["mae"] > groups["all"]["mae"] / 2


def _typed_stops(rows: Sequence[tuple[str, str, float, str | None]]) -> pl.DataFrame:
    """Stops at one circuit: (session, condition, loss, neutral kind)."""
    return pl.DataFrame(
        [
            {
                "session_id": s,
                "circuit_id": "c",
                "season": int(s[:4]),
                "driver_id": f"d{i}",
                "lap": 10,
                "condition": cond,
                "loss": loss,
                "neutral_kind": kind,
            }
            for i, (s, cond, loss, kind) in enumerate(rows)
        ],
        schema_overrides={"neutral_kind": pl.String},
    )


def test_split_model_gives_safety_car_and_vsc_their_own_share() -> None:
    rows: list[tuple[str, str, float, str | None]] = [
        (f"{y}-01-R", "green", 20.0, None) for y in (2023, 2024) for _ in range(5)
    ]
    rows += [("2023-01-R", "neutralised", 10.0, "safety_car")] * 3
    rows += [("2024-01-R", "neutralised", 18.0, "vsc")] * 3
    rows += [("2024-01-R", "neutralised", 14.0, None)]
    stops = _typed_stops(rows)
    split = PitLossModel("circuit", recency=1.0, split=True)
    split.fit(stops)
    assert split.kind_factors == pytest.approx({"safety_car": 0.5, "vsc": 0.9})
    assert split.pit_loss("c", True, "safety_car").mean_s == pytest.approx(10.0)
    assert split.pit_loss("c", True, "vsc").mean_s == pytest.approx(18.0)
    # Unknown kind: the common share of every neutralised stop.
    assert split.pit_loss("c", True).mean_s == pytest.approx(20.0 * split.neutral_factor)
    assert split.predict(stops.tail(1))[0] == pytest.approx(20.0 * split.neutral_factor)
    one = PitLossModel("circuit", recency=1.0)
    one.fit(stops)
    assert one.kind_factors == {}
    assert one.pit_loss("c", True, "vsc").mean_s == one.pit_loss("c", True).mean_s
    again = PitLossModel.from_dict(split.to_dict())
    assert again.kind_factors == split.kind_factors
    assert again.split


def test_old_saved_models_load_without_kind_factors() -> None:
    model = PitLossModel("circuit", recency=1.0)
    model.fit(_typed_stops([("2023-01-R", "green", 20.0, None)] * 3))
    data = model.to_dict()
    del data["split"], data["kind_factors"]
    assert PitLossModel.from_dict(data).factor("vsc") == model.neutral_factor


def test_a_stop_takes_the_more_severe_kind_of_its_two_laps() -> None:
    from apex.models.pit_loss import with_neutral_kind

    stops = pl.DataFrame(
        {
            "session_id": ["s"] * 3,
            "driver_id": ["a", "b", "c"],
            "lap": [5, 5, 5],
            "condition": ["neutralised", "neutralised", "green"],
        }
    )
    kinds = pl.DataFrame(
        {
            "session_id": ["s"] * 6,
            "driver_id": ["a", "a", "b", "b", "c", "c"],
            "lap": [5, 6, 5, 6, 5, 6],
            "kind": ["vsc", "safety_car", "vsc", None, "vsc", "vsc"],
        }
    )
    found = with_neutral_kind(stops, kinds).sort("driver_id")["neutral_kind"].to_list()
    assert found == ["safety_car", "vsc", None]


def test_season_update_blends_the_share_with_the_season_stops() -> None:
    rows: list[tuple[str, str, float, str | None]] = [
        ("2023-01-R", "green", 20.0, None),
    ] * 4 + [("2023-01-R", "neutralised", 10.0, "safety_car")] * 2
    model = PitLossModel("circuit", recency=1.0, split=True)
    model.fit(_typed_stops(rows))
    assert model.neutral_factor == pytest.approx(0.5)
    season = _typed_stops(
        [("2024-01-R", "neutralised", 18.0, "safety_car")] * 3
        + [("2024-01-R", "green", 30.0, None)]
    )
    updated = model.with_season(season, prior_stops=3)
    assert updated.neutral_factor == pytest.approx((3 * 0.5 + 3 * 0.9) / 6)
    assert updated.kind_factors["safety_car"] == pytest.approx((3 * 0.5 + 3 * 0.9) / 6)
    # Green estimates and the fitted model stay as they were.
    assert updated.pit_loss("c", False).mean_s == model.pit_loss("c", False).mean_s
    assert model.neutral_factor == pytest.approx(0.5)
    assert updated.season_update["stops"] == {"neutralised": 3, "safety_car": 3}
    assert PitLossModel.from_dict(updated.to_dict()).neutral_factor == updated.neutral_factor
    # No neutralised stop yet: nothing moves.
    unchanged = model.with_season(season.filter(pl.col("condition") == "green"), 3)
    assert unchanged.neutral_factor == model.neutral_factor
    with pytest.raises(ValueError, match="positive"):
        model.with_season(season, 0)
