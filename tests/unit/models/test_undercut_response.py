"""Undercut attempts, the rival-response model, calibration helpers and pace spread."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models.race_pace import split_spread
from apex.models.response import (
    ResponseModel,
    binary_report,
    calibration_error,
    calibration_floor,
    evaluate_response,
    response_rows,
)
from apex.models.undercut_data import undercut_attempts


def race(
    session: str = "2024-01-R",
    defender_stop: int | None = 11,
    swap: bool = True,
    neutral_lap: int | None = None,
    gap_ms: int = 1500,
) -> list[dict[str, Any]]:
    """Two cars: ``a`` leads, ``b`` follows ``gap_ms`` behind and pits on lap 10.

    ``a`` pits on ``defender_stop``; with ``swap`` ``b`` leads by 2 s from the row
    after ``a``'s out-lap.
    """
    rows = []
    for lap in range(2, 31):
        swapped = swap and defender_stop is not None and lap >= defender_stop + 2
        for driver in ("a", "b"):
            first = (driver == "b") == swapped
            stop = 10 if driver == "b" else defender_stop
            rows.append(
                {
                    "session_id": session,
                    "season": int(session[:4]),
                    "circuit_id": "alpha",
                    "session_type": "R",
                    "driver_id": driver,
                    "lap": lap,
                    "order_at_line": 1 if first else 2,
                    "laps_down_at_line": 0,
                    "gap_to_leader_at_line_ms": 0 if first else (2000 if swapped else gap_ms),
                    "interval_to_ahead_at_line_ms": None if first else gap_ms,
                    "compound": "medium",
                    "tyre_age_laps": lap - 1,
                    "pit_stops": 0,
                    "label_is_pit_in_lap": lap == stop,
                    "pit_source": "recorded",
                    "label_compound": "hard",
                    "label_track_status_worst": "safety_car" if lap == neutral_lap else "green",
                }
            )
    return rows


def frame(*races: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame([r for rows in races for r in rows])


def test_an_undercut_attempt_and_its_labels() -> None:
    t = undercut_attempts(frame(race()))
    assert t.height == 1
    row = t.row(0, named=True)
    assert (row["attacker"], row["defender"], row["lap"]) == ("b", "a", 10)
    assert row["gap_s"] == pytest.approx(1.5)
    assert row["response"] is True  # the defender pitted the next lap
    assert row["defender_stop_lap"] == 11
    assert row["success"] is True
    # From 1.5 s behind to 2 s ahead.
    assert row["gap_change_s"] == pytest.approx(3.5)
    assert row["green"]
    assert row["green_response"]
    assert row["laps_left_fraction"] == pytest.approx((30 - 10) / 30)


def test_failed_late_and_neutralised_attempts() -> None:
    failed = undercut_attempts(frame(race(defender_stop=15, swap=False))).row(0, named=True)
    assert (failed["response"], failed["success"]) == (False, False)
    never = undercut_attempts(frame(race(defender_stop=None))).row(0, named=True)
    assert never["defender_stop_lap"] is None
    assert never["success"] is None
    sc = undercut_attempts(frame(race(neutral_lap=11))).row(0, named=True)
    assert not sc["green"]
    assert not sc["green_response"]
    assert undercut_attempts(frame(race(gap_ms=6000))).is_empty()


def test_races_with_inferred_stops_are_left_out() -> None:
    inferred = [dict(r, pit_source="inferred") for r in race(session="2023-01-R")]
    recorded = race(session="2024-01-R")
    t = undercut_attempts(frame(inferred, recorded))
    assert t["session_id"].to_list() == ["2024-01-R"]


def test_wet_races_are_left_out() -> None:
    wet = [dict(r, compound="intermediate") for r in race()]
    assert undercut_attempts(frame(wet)).is_empty()


def attempts(n: int = 400, seed: int = 0) -> pl.DataFrame:
    """Synthetic attempts whose response depends on the defender's tyre age."""
    rng = np.random.default_rng(seed)
    age = rng.uniform(5, 35, n)
    p = 1 / (1 + np.exp(-(age - 25) / 3))
    return pl.DataFrame(
        {
            "event_id": [f"2024-{i % 20 + 1:02d}" for i in range(n)],
            "gap_s": rng.uniform(0, 5, n),
            "defender_age": age,
            "attacker_age": age + rng.normal(0, 2, n),
            "laps_left_fraction": rng.uniform(0.2, 0.8, n),
            "defender_compound": rng.choice(["soft", "medium", "hard"], n),
            "defender_stops": rng.integers(0, 2, n),
            "response": rng.random(n) < p,
            "green_response": np.ones(n, dtype=bool),
        }
    )


def test_logistic_response_beats_the_rate_and_round_trips() -> None:
    rows = attempts()
    events = sorted(rows["event_id"].unique().to_list())
    report = evaluate_response(rows, events[:15], events[15:], folds=5)
    assert report["chosen"] == "logistic"
    assert report["cv"]["logistic"]["log_loss"] < report["cv"]["rate"]["log_loss"]
    model = ResponseModel().fit(rows)
    again = ResponseModel.from_dict(model.to_dict())
    np.testing.assert_allclose(again.predict(rows), model.predict(rows))
    rate = ResponseModel("rate").fit(rows)
    np.testing.assert_allclose(rate.predict(rows), rows["response"].to_numpy().mean())
    with pytest.raises(ValueError, match="unknown"):
        ResponseModel("forest")


def test_response_rows_need_green_laps() -> None:
    rows = attempts(10).with_columns(green_response=pl.Series([True, False] * 5))
    assert response_rows(rows).height == 5


def test_calibration_error_and_its_noise_floor() -> None:
    p = np.linspace(0.05, 0.95, 200)
    assert calibration_error((p > 0.5).astype(float), p) > 0.15
    rng = np.random.default_rng(1)
    y = (rng.random(200_000) < np.tile(p, 1000)).astype(float)
    assert calibration_error(y, np.tile(p, 1000)) < 0.01
    floor_small, floor_large = calibration_floor(p[::10]), calibration_floor(np.tile(p, 20))
    assert floor_small > floor_large
    report = binary_report((p > 0.5).astype(float), p)
    assert {"log_loss", "brier", "ece", "ece_floor", "reliability"} <= set(report)


def test_pace_spread_separates_the_field_wide_part() -> None:
    rng = np.random.default_rng(3)
    rows = []
    for session in range(30):
        for origin in (10, 15, 20, 25):
            common = rng.normal(0, 0.3)
            for _ in range(15):
                rows.append((f"s{session}", origin, common + rng.normal(0, 0.2)))
    errors = pl.DataFrame(rows, schema=["session_id", "origin", "error"], orient="row")
    individual, common = split_spread(errors)
    assert individual == pytest.approx(0.2, rel=0.15)
    assert common == pytest.approx(0.3, rel=0.25)
