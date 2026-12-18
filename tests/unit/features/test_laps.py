"""The lap feature set: column roles, as-of extraction and leakage guards."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import polars as pl
import pytest

from apex.domain.enums import TrackStatus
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
    hold_until_restart,
    lap_rows,
)
from apex.features.store import SCHEMA, clean_lap_filter, to_frame
from apex.racestate import apply, initial_state
from apex.racestate.state import RaceControlEntry
from tests.unit.racestate.factory import (
    SESSION,
    T0,
    lap,
    pit,
    race_control,
    synthetic_race,
    weather,
)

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


# ----------------------------------------------------------------- pit stops


def stop_race(out_laps: dict[str, int], laps: int = 6) -> list[EventEnvelope]:
    """Four cars without pit records; ``out_laps`` gives a car's flagged out-lap."""
    return [
        lap(
            driver,
            number,
            T0 + timedelta(seconds=90 * number, milliseconds=100 * index),
            out_lap=out_laps.get(driver) == number,
        )
        for index, driver in enumerate(DRIVERS)
        for number in range(1, laps + 1)
    ]


def column(built: list[dict[str, Any]], driver: str, name: str) -> dict[int, Any]:
    return {r["lap"]: r[name] for r in built if r["driver_id"] == driver}


def test_recorded_stops_are_marked_as_recorded() -> None:
    built = rows(synthetic_race(seed=11))

    assert {r["pit_source"] for r in built} == {"recorded"}
    assert all(r["label_is_pit_in_lap"] is not None for r in built)


def test_without_pit_records_the_lap_before_an_out_lap_is_an_in_lap() -> None:
    built = rows(stop_race({"driver_a": 4}))

    assert {r["pit_source"] for r in built} == {"inferred"}
    assert column(built, "driver_a", "label_is_pit_in_lap") == {
        2: False,
        3: True,
        4: False,
        5: False,
        6: None,
    }


def test_without_pit_records_the_last_lap_has_no_in_lap_label() -> None:
    built = rows(stop_race({}))

    for row in built:
        if row["lap"] == 6:
            assert row["label_is_pit_in_lap"] is None
            assert "label_is_pit_in_lap:no_following_lap" in row["label_unknown"]
        else:
            assert row["label_is_pit_in_lap"] is False


def test_unknown_out_lap_flags_leave_stops_unknown() -> None:
    # Neither pit records nor out-lap flags: nothing says whether a car stopped.
    without = [
        e
        for e in synthetic_race(seed=12)
        if e.event_type not in (EventType.PIT_ENTRY, EventType.PIT_EXIT)
    ]
    built = rows(without)

    assert built
    for row in built:
        assert row["label_is_pit_in_lap"] is None
        # Lap 1 cannot hide a completed stop; every later lap can.
        assert row["pit_stops"] == (0 if row["lap"] == 2 else None)


def test_inferred_stops_count_once_the_out_lap_is_complete() -> None:
    inferred = rows(stop_race({"driver_a": 4}))

    assert column(inferred, "driver_a", "pit_stops") == {2: 0, 3: 0, 4: 0, 5: 1, 6: 1}
    assert column(inferred, "driver_b", "pit_stops") == {2: 0, 3: 0, 4: 0, 5: 0, 6: 0}

    # The same race with the stop recorded gives the same counts and in-lap.
    recorded = rows(
        [*stop_race({"driver_a": 4}), *pit("driver_a", T0 + timedelta(seconds=269), 22_000, 3)]
    )
    assert column(recorded, "driver_a", "pit_stops") == column(inferred, "driver_a", "pit_stops")
    assert column(recorded, "driver_a", "label_is_pit_in_lap")[3] is True


def test_a_lap_that_was_never_seen_makes_the_inferred_count_unknown() -> None:
    events = [
        e for e in stop_race({"driver_a": 4}) if not (e.driver_id == "driver_a" and e.lap == 3)
    ]
    built = [r for r in rows(events) if r["driver_id"] == "driver_a"]

    # Lap 3 might have been an out-lap.
    assert column(built, "driver_a", "pit_stops") == {2: 0, 5: None, 6: None}
    assert all("pit_stops:lap_not_seen" in r["unknown"] for r in built if r["lap"] > 3)
    assert column(built, "driver_a", "label_is_pit_in_lap")[2] is None


def test_inferred_stops_use_only_laps_known_at_the_cutoff() -> None:
    events = stop_race({"driver_a": 4, "driver_c": 3})
    late = timedelta(seconds=200)
    events = [
        e.model_copy(update={"available_at_utc": e.available_at_utc + late})
        if e.driver_id == "driver_a" and e.lap == 4
        else e
        for e in events
    ]
    built = rows(events)

    assert built
    for row in built:
        reference = features_as_of(
            events, DRIVERS, CONTEXT, row["driver_id"], row["lap"], row["cutoff_utc"]
        )
        assert known(row) == reference


def test_an_unknown_in_lap_is_not_clean() -> None:
    frame = to_frame(rows(synthetic_race(seed=9))).with_columns(
        pl.col("label_is_pit_out_lap").fill_null(value=False)
    )
    unknown = frame.with_columns(label_is_pit_in_lap=pl.lit(None, dtype=pl.Boolean))

    assert frame.select(keep=clean_lap_filter())["keep"].any()
    assert unknown.select(keep=clean_lap_filter())["keep"].to_list() == [False] * frame.height


def _entry(minute: float, message: str, category: str = "Other") -> RaceControlEntry:
    return RaceControlEntry(
        time_utc=T0 + timedelta(minutes=minute),
        lap=None,
        category=category,
        flag=None,
        scope=None,
        sector=None,
        message=message,
    )


def test_laps_to_the_grid_before_a_standing_restart_stay_behind_the_safety_car() -> None:
    """Monza 2026: released by message, then an extra formation lap, then the start."""
    sc, green = TrackStatus.SAFETY_CAR, TrackStatus.GREEN
    timeline = [(T0, green), (T0 + timedelta(minutes=10), sc), (T0 + timedelta(minutes=11), green)]
    messages = [
        _entry(0, "SESSION STARTED", "SessionStatus"),
        _entry(11, "STANDING START"),
        _entry(13, "EXTRA FORMATION LAP"),
    ]
    assert hold_until_restart(timeline, messages) == [
        (T0, green),
        (T0 + timedelta(minutes=10), sc),
        (T0 + timedelta(minutes=16), green),
    ]


def test_the_announcement_of_the_normal_start_changes_nothing() -> None:
    timeline = [(T0, TrackStatus.GREEN)]
    messages = [_entry(-2, "STANDING START"), _entry(0, "SESSION STARTED", "SessionStatus")]
    assert hold_until_restart(timeline, messages) == timeline


def test_a_virtual_safety_car_during_the_hold_is_kept() -> None:
    vsc = (T0 + timedelta(minutes=12), TrackStatus.VSC)
    timeline = [(T0, TrackStatus.GREEN), vsc]
    messages = [_entry(0, "SESSION STARTED", "SessionStatus"), _entry(11, "STANDING START")]
    assert hold_until_restart(timeline, messages)[-1] == vsc


def test_a_row_during_the_way_to_the_grid_knows_no_restart() -> None:
    """The planned end of the hold is in the future: not known, and no leakage error."""
    events = [
        *synthetic_race(seed=3),
        race_control(T0, "SESSION STARTED", category="SessionStatus"),
        race_control(T0 + timedelta(minutes=5), "STANDING START"),
    ]
    built = rows(sorted(events, key=lambda e: e.available_at_utc))
    hold = [r for r in built if timedelta(minutes=5) < r["cutoff_utc"] - T0 < timedelta(minutes=8)]
    assert hold
    for row in hold:
        reference = features_as_of(
            events, DRIVERS, CONTEXT, row["driver_id"], row["lap"], row["cutoff_utc"]
        )
        assert known(row) == reference
        assert row["label_track_status_worst"] != "green"
