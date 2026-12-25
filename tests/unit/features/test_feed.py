"""The race feed and the race picture on time, on a synthetic race."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import groupby

import polars as pl
import pytest

from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.domain.events.types import EventType
from apex.features.feed import RaceFeed
from apex.features.laps import (
    Role,
    SessionContext,
    availability_order,
    columns_with,
    lap_rows,
    pit_source_of,
)
from apex.features.store import to_frame
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features, snapshot_on_time
from tests.unit.racestate.factory import SESSION, T0, event, synthetic_race

DRIVERS = [f"driver_{c}" for c in "abcd"]
CONTEXT = SessionContext(SESSION, 2024, "bahrain", "R", {d: "team_x" for d in DRIVERS})
LAPS = 12


def feed_until(events: list[EventEnvelope], end: datetime | None = None) -> RaceFeed:
    feed = RaceFeed(CONTEXT, DRIVERS, pit_source_of(events))
    for moment, batch in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        if end is not None and moment > end:
            break
        feed.apply(batch, moment)
    return feed


def crossing(events: list[EventEnvelope], driver: str, lap: int) -> datetime:
    return next(
        e.available_at_utc
        for e in events
        if e.event_type is EventType.LAP_COMPLETED and (e.driver_id, e.lap) == (driver, lap)
    )


def picture(events: list[EventEnvelope], driver: str, lap: int) -> RaceSnapshot:
    now = crossing(events, driver, lap)
    feed = feed_until(events, now)
    return snapshot_on_time(feed.table(), driver, LAPS, now, feed.track_status(), feed.retired())


def first_and_last(events: list[EventEnvelope], lap: int) -> tuple[str, str]:
    order = sorted(DRIVERS, key=lambda d: crossing(events, d, lap))
    return order[0], order[-1]


def test_finished_laps_have_the_row_of_the_feature_store() -> None:
    events = synthetic_race(seed=1, laps=LAPS)
    stored = to_frame(lap_rows(events, DRIVERS, CONTEXT).rows)
    known = feed_until(events).table()
    assert known.filter(pl.col("label_lap_end_utc").is_not_null()).equals(stored)


def test_a_lap_under_way_has_features_but_no_result() -> None:
    events = synthetic_race(seed=1, laps=LAPS)
    first, _ = first_and_last(events, 5)
    table = feed_until(events, crossing(events, first, 5)).table()
    row = table.filter((pl.col("driver_id") == first) & (pl.col("lap") == 6)).to_dicts()[0]
    later = [*columns_with(Role.TARGET), *columns_with(Role.LABEL)]
    assert all(row[name] is None for name in later if name != "label_unknown")
    assert "target_lap_time_ms:lap_not_completed" in row["label_unknown"]
    stored = to_frame(lap_rows(events, DRIVERS, CONTEXT).rows)
    same = stored.filter((pl.col("driver_id") == first) & (pl.col("lap") == 6)).to_dicts()[0]
    assert {c: row[c] for c in columns_with(Role.FEATURE)} == {
        c: same[c] for c in columns_with(Role.FEATURE)
    }


def test_later_events_change_nothing() -> None:
    events = synthetic_race(seed=2, laps=LAPS)
    now = crossing(events, "driver_b", 6)
    short = [e for e in events if e.available_at_utc <= now]
    assert feed_until(events, now).table().equals(feed_until(short).table())


def test_time_only_moves_forward() -> None:
    feed = feed_until(synthetic_race(seed=2), T0 + timedelta(minutes=3))
    with pytest.raises(ValueError, match="forward"):
        feed.apply([], T0)


def test_the_last_car_sees_the_same_race_as_at_the_end_of_the_lap() -> None:
    events = synthetic_race(seed=3, laps=LAPS)
    _, last = first_and_last(events, 8)
    stored = to_frame(lap_rows(events, DRIVERS, CONTEXT).rows)
    on_time, full = picture(events, last, 8), snapshot_from_features(stored, 8, LAPS)
    assert on_time.cars == full.cars
    assert on_time.cutoff_utc == full.cutoff_utc


def test_cars_still_on_their_lap_are_carried_forward_and_marked() -> None:
    events = synthetic_race(seed=3, laps=LAPS)
    first, _ = first_and_last(events, 8)
    found = picture(events, first, 8)
    assert found.car(first).position == 1
    assert not found.car(first).estimated_time
    others = [c for c in found.cars if c.driver_id != first]
    assert len(others) == len(DRIVERS) - 1
    assert all(c.estimated_time and c.race_time_s > 0 for c in others)
    assert [c.position for c in found.cars] == [1, 2, 3, 4]
    assert any("carried forward" in note for note in found.notes)
    before = feed_until(events, crossing(events, first, 8)).table()
    for car in others:
        seen = before.filter(pl.col("driver_id") == car.driver_id).sort("lap").to_dicts()[-1]
        if not car.in_pit and seen["lap"] == 8:
            assert car.tyre_age == seen["tyre_age_laps"] + 1


def test_cars_carried_forward_to_the_same_time_keep_one_order() -> None:
    events = synthetic_race(seed=3, laps=LAPS)
    first, _ = first_and_last(events, 8)
    now = crossing(events, first, 8)
    tied = pl.col("driver_id") != first
    table = (
        feed_until(events, now)
        .table()
        .with_columns(
            order_at_line=pl.when(tied).then(2).otherwise(pl.col("order_at_line")),
            gap_to_leader_at_line_ms=pl.when(tied)
            .then(100)
            .otherwise(pl.col("gap_to_leader_at_line_ms")),
        )
        .cast({"order_at_line": pl.Int64})
    )
    found = {
        tuple(c.driver_id for c in snapshot_on_time(table, first, LAPS, now, "green").cars)
        for _ in range(60)
    }
    assert len(found) == 1


def test_a_car_that_entered_the_pits_is_stopping() -> None:
    events = synthetic_race(seed=4, laps=LAPS)
    entry = next(
        e
        for e in events
        if e.event_type is EventType.PIT_ENTRY and crossing(events, e.driver_id or "", e.lap or 0)
    )
    driver, lap = str(entry.driver_id), int(entry.lap or 0)
    found = picture(events, driver, lap).car(driver)
    assert found.in_pit
    assert found.stops == 1


def test_a_retired_car_is_left_out_once_it_is_known() -> None:
    events = synthetic_race(seed=3, laps=LAPS)
    first, last = first_and_last(events, 8)
    now = crossing(events, first, 8)
    out = event(
        p.CarRetired(reason="engine"),
        now - timedelta(seconds=30),
        endpoint="race_control",
        driver=last,
        lap=8,
    )
    kept = [
        e for e in events if e.driver_id != last or e.event_time_utc < now - timedelta(seconds=30)
    ]
    found = picture([*kept, out], first, 8)
    assert last not in {c.driver_id for c in found.cars}
    feed = feed_until([*kept, out], now)
    with pytest.raises(LookupError, match="not running"):
        snapshot_on_time(feed.table(), last, LAPS, now, "green", feed.retired())


def test_a_safety_car_since_the_line_is_marked_as_just_out() -> None:
    events = synthetic_race(seed=3, laps=LAPS)
    first, _ = first_and_last(events, 8)
    now = crossing(events, first, 8)
    table = feed_until(events, now).table().with_columns(track_status=pl.lit("green"))

    def seen(rows: pl.DataFrame, status: str) -> bool:
        return snapshot_on_time(rows, first, LAPS, now, status).neutral_first

    assert seen(table, "safety_car")
    assert seen(table, "vsc")
    assert not seen(table, "green")
    # Already out when the car crossed the line: the lap it came out on is over.
    out = table.with_columns(track_status=pl.lit("safety_car"))
    assert not seen(out, "safety_car")
