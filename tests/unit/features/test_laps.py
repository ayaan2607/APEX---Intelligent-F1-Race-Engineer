"""The lap feature set: column roles, as-of extraction and leakage guards."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import polars as pl
import pytest

from apex.domain.events import EventEnvelope
from apex.domain.events.types import EventType
from apex.features.laps import (
    COLUMN_NAMES,
    COLUMNS,
    LeakageError,
    Role,
    SessionContext,
    columns_with,
    features_as_of,
    features_at,
    lap_rows,
)
from apex.features.store import clean_lap_filter
from apex.racestate import apply, initial_state
from apex.streaming.features import SCHEMA, to_frame
from tests.unit.racestate.factory import SESSION, T0, lap, synthetic_race, weather

DRIVERS = [f"driver_{c}" for c in "abcd"]
CONTEXT = SessionContext(SESSION, 2024, "bahrain", "R", {d: "team_x" for d in DRIVERS})
CHECKED = (*columns_with(Role.KEY), *columns_with(Role.META), *columns_with(Role.FEATURE))


def known(row: dict[str, Any]) -> dict[str, Any]:
    return {c: row[c] for c in CHECKED}


def rows(events: list[EventEnvelope]) -> list[dict[str, Any]]:
    return lap_rows(events, DRIVERS, CONTEXT).rows


def test_every_column_has_one_role_and_targets_and_labels_are_marked() -> None:
    assert len(set(COLUMN_NAMES)) == len(COLUMN_NAMES)
    for column in COLUMNS:
        assert column.name.startswith("target_") == (column.role is Role.TARGET), column
        assert column.name.startswith("label_") == (column.role is Role.LABEL), column
    assert list(SCHEMA.names()) == list(COLUMN_NAMES)


def test_every_row_equals_a_replay_truncated_at_its_cutoff() -> None:
    events = synthetic_race(seed=1)
    built = rows(events)

    assert built
    for row in built:
        reference = features_as_of(
            events, DRIVERS, CONTEXT, row["driver_id"], row["lap"], row["cutoff_utc"]
        )
        assert known(row) == reference
        assert row["features_as_of_utc"] <= row["cutoff_utc"]


def test_changing_later_events_does_not_change_earlier_rows() -> None:
    events = synthetic_race(seed=2)
    split = T0 + timedelta(minutes=5)
    altered = [
        lap(e.driver_id or "", e.lap or 0, e.event_time_utc, 120_000)
        if e.event_type is EventType.LAP_COMPLETED and e.available_at_utc > split
        else e
        for e in events
    ]
    altered.append(weather(split + timedelta(seconds=1), air_temp_c=40.0))

    before = {(r["driver_id"], r["lap"]): known(r) for r in rows(events)}
    after = {(r["driver_id"], r["lap"]): known(r) for r in rows(altered)}
    early = [k for k, r in before.items() if r["cutoff_utc"] <= split]
    assert early
    assert all(before[k] == after[k] for k in early)
    assert any(before[k] != after[k] for k in before if k not in early)


def test_an_event_is_not_used_before_it_is_available() -> None:
    events = synthetic_race(seed=3)
    # Observed after the race's last regular sample (T0 + 5 min), published late.
    late = weather(T0 + timedelta(minutes=5, seconds=30), air_temp_c=35.0)
    delayed = late.model_copy(
        update={"available_at_utc": late.available_at_utc + timedelta(minutes=2)}
    )
    built = rows([*events, delayed])

    window = [
        r for r in built if late.event_time_utc <= r["cutoff_utc"] < delayed.available_at_utc
    ]
    after = [r for r in built if r["cutoff_utc"] >= delayed.available_at_utc]
    assert window
    assert after
    assert all(r["air_temp_c"] != 35.0 for r in window)
    assert all(r["air_temp_c"] == 35.0 for r in after)


def test_a_value_known_after_the_cutoff_is_refused() -> None:
    state = initial_state(SESSION, DRIVERS)
    state, _ = apply(state, lap("driver_a", 1, T0 + timedelta(seconds=90)))

    with pytest.raises(LeakageError, match="after the cutoff"):
        features_at(state, "driver_a", 2, T0 + timedelta(seconds=89), CONTEXT)


def test_lap_one_and_laps_never_started_have_no_row() -> None:
    built = lap_rows(synthetic_race(seed=4, laps=6), DRIVERS, CONTEXT)

    assert {r["lap"] for r in built.rows} == set(range(2, 7))
    assert len(built.rows) == len(DRIVERS) * 5
    assert built.findings == {"no_target_lap": len(DRIVERS)}


def test_tyre_change_is_a_label_until_the_new_stint_is_known() -> None:
    built = rows(synthetic_race(seed=5))
    pit_in = [r for r in built if r["label_is_pit_in_lap"]]

    assert len(pit_in) == len(DRIVERS)
    for row in pit_in:
        following = next(
            r for r in built if r["driver_id"] == row["driver_id"] and r["lap"] == row["lap"] + 1
        )
        # The next lap starts before the car leaves the pit lane on new tyres:
        # at its cutoff the old set is still the known one.
        assert following["compound"] == "medium"
        assert following["label_compound"] == "hard"
        assert following["label_tyre_age_laps"] == 1


def test_safety_car_laps_are_labelled() -> None:
    built = rows(synthetic_race(seed=6))

    worst = {r["label_track_status_worst"] for r in built}
    assert {"green", "safety_car"} <= worst
    for row in built:
        if row["track_status"] == "safety_car":
            assert row["label_track_status_worst"] == "safety_car"


def test_unknown_values_are_listed_with_reasons() -> None:
    built = rows(synthetic_race(seed=7))
    leader_row = next(r for r in built if r["order_at_line"] == 1)

    assert leader_row["interval_to_ahead_at_line_ms"] is None
    assert any(u.startswith("interval_to_ahead_at_line_ms:") for u in leader_row["unknown"])
    assert all(r["target_sector_1_ms"] is None for r in built)
    assert all("target_sector_1_ms:not_provided_by_source" in r["label_unknown"] for r in built)


def test_frame_has_declared_types_and_is_sorted() -> None:
    frame = to_frame(list(reversed(rows(synthetic_race(seed=8)))))

    assert frame.schema == SCHEMA
    assert frame.select("driver_id", "lap").rows() == sorted(
        frame.select("driver_id", "lap").rows()
    )
    assert to_frame([]).schema == SCHEMA


def test_clean_lap_filter_drops_pit_and_neutralised_laps() -> None:
    frame = to_frame(rows(synthetic_race(seed=9)))
    # The synthetic laps carry no out-lap flag: unknown is never clean.
    assert frame.filter(clean_lap_filter()).height == 0
    frame = frame.with_columns(pl.col("label_is_pit_out_lap").fill_null(value=False))
    clean = frame.filter(clean_lap_filter())

    assert 0 < clean.height < frame.height
    assert clean.filter(pl.col("label_is_pit_in_lap")).height == 0
    assert set(clean["label_track_status_worst"]) == {"green"}


def test_neutralised_laps_are_left_out_of_recent_pace() -> None:
    built = rows(synthetic_race(seed=10))

    under_sc = [r for r in built if r["track_status"] == "safety_car"]
    assert under_sc
    assert all(r["last_lap_green"] is False for r in under_sc)
    assert any(r["last_lap_green"] for r in built)
    for row in built:
        if row["recent_laps"] and row["compound"] == row["label_compound"]:
            # Only green laps count, so the median never takes an SC-length lap. (On
            # an out-lap the slow in-lap is still in the known stint: the tyre change
            # is not yet known at the cutoff.)
            assert row["recent_median_lap_ms"] < 100_000
