"""Comparison rules of the Jolpica vs OpenF1 reconciliation, and start corroboration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from apex.ingestion.openf1_timing import start_is_corroborated
from apex.ingestion.reconciliation import (
    SessionComparison,
    compare_laps,
    compare_pit_stops,
    compare_results,
)

T0 = datetime(2024, 3, 2, 15, tzinfo=UTC)


def lap(driver: str, number: int, time: float | None) -> dict[str, Any]:
    return {"driver_id": driver, "lap_number": number, "lap_time_s": time}


def test_lap_times_within_a_millisecond_agree() -> None:
    c = SessionComparison("s")
    compare_laps(
        c,
        [lap("a", 1, 90.5), lap("a", 2, 90.6), lap("a", 3, None), lap("a", 4, 91.0)],
        [lap("a", 1, 90.5005), lap("a", 2, 90.7), lap("a", 3, 92.0), lap("b", 1, 90.0)],
    )
    assert c.compared == {"laps": 5}
    assert c.differences == {
        "lap_time": 1,
        "lap_time_missing": 1,
        "lap_only_jolpica": 1,
        "lap_only_openf1": 1,
    }
    assert c.examples["lap_time"] == ["a lap 2: jolpica 90.6 vs openf1 90.7"]


def stop(driver: str, lap_number: int, lane: float, at: datetime) -> dict[str, Any]:
    return {"driver_id": driver, "lap_number": lap_number, "lane_s": lane, "time_utc": at}


def test_pit_stops_compare_lane_time_and_utc_time() -> None:
    c = SessionComparison("s")
    compare_pit_stops(
        c,
        [stop("a", 10, 22.0, T0), stop("b", 12, 22.0, T0), stop("c", 5, 22.0, T0)],
        [
            stop("a", 10, 22.4, T0 + timedelta(seconds=30)),
            stop("b", 12, 23.0, T0 + timedelta(hours=1)),
        ],
    )
    assert c.differences == {"pit_only_jolpica": 1, "pit_lane_time": 1, "pit_time_utc": 1}


def test_results_compare_classification_and_ignore_unknowns() -> None:
    c = SessionComparison("s")
    jolpica: list[dict[str, Any]] = [
        {"driver_id": "a", "position": 1, "number_of_laps": 57, "points": 25.0, "dnf": False},
        {"driver_id": "b", "position": None, "number_of_laps": 30, "points": 0.0, "dnf": True},
    ]
    openf1: list[dict[str, Any]] = [
        {"driver_id": "a", "position": 1, "number_of_laps": 57, "points": 26.0, "dnf": False},
        {"driver_id": "b", "position": 19, "number_of_laps": 30, "points": 0.0, "dnf": None},
    ]
    compare_results(c, jolpica, openf1)
    assert c.differences == {"result_points": 1}


def test_start_is_corroborated_only_by_a_nearby_first_lap() -> None:
    assert start_is_corroborated(T0, T0 + timedelta(minutes=2))
    assert start_is_corroborated(T0, T0 - timedelta(minutes=5))
    assert not start_is_corroborated(T0, T0 + timedelta(hours=3))
    assert not start_is_corroborated(T0, T0 - timedelta(days=1))
    assert not start_is_corroborated(T0, None)
