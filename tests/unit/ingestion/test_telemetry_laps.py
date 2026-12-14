"""Per-lap telemetry aggregation and session frame building."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from apex.domain.enums import TelemetryKind
from apex.ingestion.telemetry import build_session_frame
from apex.ingestion.telemetry_laps import lap_aggregates, lap_intervals
from apex.sources.openf1.telemetry import frame_schema

T0 = datetime(2024, 3, 2, 15, 0, tzinfo=UTC)


def _laps(rows: list[tuple[str, int, datetime | None, float | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        rows,
        schema={
            "driver_id": pl.String(),
            "lap_number": pl.Int32(),
            "start_utc": pl.Datetime("us", "UTC"),
            "lap_time_s": pl.Float64(),
        },
        orient="row",
    )


def _car(driver: str, seconds: list[float], **values: list[int]) -> pl.DataFrame:
    n = len(seconds)
    data = {
        "driver_id": [driver] * n,
        "date": [T0 + timedelta(seconds=s) for s in seconds],
        "speed": values.get("speed", [200] * n),
        "rpm": values.get("rpm", [10000] * n),
        "n_gear": values.get("n_gear", [7] * n),
        "throttle": values.get("throttle", [100] * n),
        "brake": values.get("brake", [0] * n),
        "drs": values.get("drs", [0] * n),
    }
    return pl.DataFrame(data).with_columns(pl.col("date").dt.cast_time_unit("us"))


def test_lap_without_duration_ends_at_next_lap_and_unknown_laps_are_skipped() -> None:
    laps = _laps(
        [
            ("a", 1, T0, None),  # ends at lap 2's start
            ("a", 2, T0 + timedelta(seconds=10), 10.0),
            ("a", 3, T0 + timedelta(seconds=20), None),  # no duration, no next lap
            ("b", 1, None, 9.0),  # no start
        ]
    )
    intervals, stats = lap_intervals(laps)

    assert intervals["lap_number"].to_list() == [1, 2]
    assert intervals["lap_end"][0] == T0 + timedelta(seconds=10)
    assert (stats.laps, stats.no_interval, stats.end_from_next_lap) == (4, 2, 1)


def test_samples_are_assigned_half_open_and_gaps_include_lap_edges() -> None:
    laps = _laps([("a", 1, T0, 10.0), ("a", 2, T0 + timedelta(seconds=10), 10.0)])
    car = _car(
        "a",
        [1, 2, 3, 9, 10, 11],  # lap 1: 1,2,3,9 (gap 6 s); sample at 10 belongs to lap 2
        throttle=[100, 100, 50, 0, 100, 99],
        brake=[0, 0, 100, 100, 0, 0],
        n_gear=[7, 7, 6, 6, 7, 8],
        drs=[12, 0, 0, 8, 10, 14],
    )
    aggregates, stats = lap_aggregates(car, laps)
    lap1, lap2 = aggregates.to_dicts()

    assert (lap1["samples"], lap2["samples"]) == (4, 2)
    assert lap1["max_gap_s"] == pytest.approx(6.0)
    assert lap2["max_gap_s"] == pytest.approx(9.0)  # from last sample (11 s) to lap end (20 s)
    assert lap1["full_throttle_frac"] == pytest.approx(0.5)
    assert lap1["brake_frac"] == pytest.approx(0.5)
    assert lap1["drs_open_frac"] == pytest.approx(0.25)  # 8 is "eligible", not open
    assert lap2["drs_open_frac"] == pytest.approx(1.0)
    assert lap1["gear_changes"] == 1
    assert stats.aggregated == 2
    assert stats.unassigned_samples == 0


def test_samples_outside_laps_are_counted_and_laps_without_samples_have_no_row() -> None:
    laps = _laps([("a", 1, T0, 5.0), ("a", 2, T0 + timedelta(seconds=60), 5.0)])
    aggregates, stats = lap_aggregates(_car("a", [1, 30, 31]), laps)

    assert aggregates["lap_number"].to_list() == [1]
    assert (stats.no_samples, stats.unassigned_samples) == (1, 2)


def _window(rows: list[tuple[int, int, int]]) -> pl.DataFrame:
    """(car number, second, throttle) rows as a parsed car-data window."""
    return pl.DataFrame(
        {
            "driver_number": [r[0] for r in rows],
            "date": [T0 + timedelta(seconds=r[1]) for r in rows],
            "speed": [200] * len(rows),
            "rpm": [10000] * len(rows),
            "n_gear": [7] * len(rows),
            "throttle": [r[2] for r in rows],
            "brake": [0] * len(rows),
            "drs": [0] * len(rows),
        },
        schema=frame_schema(TelemetryKind.CAR_DATA),
    )


def test_session_frame_reports_duplicates_conflicts_unknown_cars_and_missing_drivers() -> None:
    frames = [
        _window([(1, 0, 100), (1, 1, 100), (1, 1, 100)]),  # exact duplicate
        _window([(1, 2, 100), (1, 2, 50), (99, 2, 104)]),  # conflict; unknown car; >100
    ]
    built = build_session_frame(TelemetryKind.CAR_DATA, "2024-01-R", frames, {1: "a", 16: "b"})

    v = built.validation
    assert (v["rows_received"], v["duplicates_dropped"], v["conflicting_samples_dropped"]) == (
        6,
        1,
        1,
    )
    assert v["unmapped_car_numbers"] == [99]
    assert v["drivers_missing"] == ["b"]
    assert v["out_of_range"] == {"throttle": 1}
    assert built.frame.height == 4
    assert built.frame.columns[:3] == ["driver_id", "driver_number", "date"]
    assert {i.rule for i in built.issues} == {
        "telemetry_duplicates",
        "telemetry_conflicting_samples",
        "telemetry_unmapped_car_number",
        "telemetry_driver_missing",
        "telemetry_value_out_of_range",
    }


def test_stationary_104_is_a_sentinel_but_moving_104_is_out_of_range() -> None:
    frame = _window([(1, 0, 104), (1, 1, 104)]).with_columns(
        pl.Series("speed", [0, 150], dtype=pl.Int32),
        pl.Series("brake", [104, 0], dtype=pl.Int32),
    )
    built = build_session_frame(TelemetryKind.CAR_DATA, "2024-01-FP1", [frame], {1: "a"})

    assert built.validation["stationary_sentinels"] == {"throttle": 1, "brake": 1}
    assert built.validation["out_of_range"] == {"throttle": 1}
    assert built.frame["throttle"].to_list() == [104, 104]  # stored as given


def test_pedal_sentinels_are_left_out_of_lap_aggregates() -> None:
    laps = _laps([("a", 1, T0, 10.0)])
    car = _car("a", [1, 2, 3, 4], throttle=[100, 50, 104, 104], brake=[0, 100, 104, 104])
    (lap,) = lap_aggregates(car, laps)[0].to_dicts()

    assert lap["samples"] == 4
    assert lap["throttle_mean_pct"] == pytest.approx(75.0)
    assert lap["full_throttle_frac"] == pytest.approx(0.5)
    assert lap["brake_frac"] == pytest.approx(0.5)
