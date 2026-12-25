"""Live records become the events of the stored race, whatever order they arrive in."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apex.domain.enums import EventMode, QualityFlag, SessionType
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.ingestion.live_events import EventChanges, LiveTiming, Message, Snapshot
from tests.fakes.openf1_race import CARS, KEY, LAP_S, START, Records, race_records

SESSION = "2024-01-R"
NOW = START + timedelta(hours=2)


def timing(mode: EventMode = EventMode.SIMULATED) -> LiveTiming:
    return LiveTiming(SESSION, KEY, SessionType.R, CARS, START, mode)


def everything(records: Records) -> LiveTiming:
    out = timing()
    for topic, rows in records.items():
        out.snapshot(Snapshot(topic, tuple(rows), 0), NOW)
    return out


def content(events: list[EventEnvelope]) -> dict[Any, Any]:
    return {
        e.event_id: (e.event_time_utc, e.available_at_utc, e.lap, e.quality, e.payload)
        for e in events
    }


def lap(number: int = 1, car: int = 7, **values: Any) -> dict[str, Any]:
    record = {
        "session_key": KEY,
        "driver_number": car,
        "lap_number": number,
        "date_start": (START + timedelta(seconds=LAP_S * (number - 1))).isoformat(),
        "lap_duration": None,
        "is_pit_out_lap": False,
    }
    return {**record, **values}


def laps_of(changes: EventChanges) -> list[p.LapCompleted]:
    return [e.payload for e in changes.changed if isinstance(e.payload, p.LapCompleted)]


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(order=st.randoms(use_true_random=False))
def test_any_order_of_messages_gives_the_same_events(order: Any) -> None:
    records = race_records(laps=7)
    messages = [
        Message(topic, {**row, "_id": n, "_key": f"{topic}{n}"})
        for n, (topic, row) in enumerate(((t, r) for t, rs in records.items() for r in rs), 1)
    ]
    order.shuffle(messages)
    out = timing()
    for message in [*messages, *messages[:10]]:
        out.message(message, NOW)
    assert content(out.events) == content(everything(records).events)
    assert out.stats["duplicate"] == 10


def test_a_lap_is_an_event_once_its_end_is_known() -> None:
    out = timing()
    assert not out.message(Message("laps", lap(_id=1)), NOW)
    assert not out.message(Message("laps", lap(_id=2, duration_sector_1=30.0)), NOW)
    done = out.message(Message("laps", lap(_id=3, duration_sector_1=30.0, lap_duration=90.0)), NOW)
    assert [x.lap_time_ms for x in laps_of(done)] == [90000]
    assert done.changed[0].ingest_time_utc == NOW
    assert done.changed[0].mode is EventMode.SIMULATED


def test_an_older_version_arriving_late_changes_nothing() -> None:
    out = timing()
    out.message(Message("laps", lap(_id=5, lap_duration=90.0)), NOW)
    assert not out.message(Message("laps", lap(_id=2)), NOW)
    assert out.stats["older_version"] == 1


def test_a_message_never_makes_a_known_value_unknown_but_a_snapshot_can() -> None:
    out = timing()
    out.message(Message("laps", lap(_id=1, lap_duration=90.0)), NOW)
    assert not out.message(Message("laps", lap(_id=2, lap_duration=None, st_speed=300.0)), NOW)
    gone = out.snapshot(Snapshot("laps", (lap(),), after_id=2), NOW)
    assert len(gone.withdrawn) == 1
    assert out.events == []


def test_a_snapshot_beats_messages_sent_before_it_and_loses_to_later_ones() -> None:
    out = timing()
    out.message(Message("laps", lap(_id=4, lap_duration=95.0)), NOW)
    fixed = out.snapshot(Snapshot("laps", (lap(lap_duration=90.0),), after_id=4), NOW)
    assert [x.lap_time_ms for x in laps_of(fixed)] == [90000]
    assert not out.message(Message("laps", lap(_id=3, lap_duration=99.0)), NOW)
    later = out.message(Message("laps", lap(_id=5, lap_duration=91.0)), NOW)
    assert [x.lap_time_ms for x in laps_of(later)] == [91000]


def test_an_object_that_changes_its_lap_number_is_not_counted_twice() -> None:
    out = timing()
    first = lap(1, _id=1, _key="a", lap_duration=90.0)
    out.message(Message("laps", first), NOW)
    out.message(Message("laps", lap(2, _id=2, _key="a", lap_duration=90.0)), NOW)
    assert [e.lap for e in out.events] == [2]


@pytest.mark.parametrize(
    ("record", "reason"),
    [
        (lap(_id=1, session_key=1), "other_session"),
        (lap(_id=1, lap_number="?"), "invalid"),
    ],
)
def test_unusable_records_are_counted(record: dict[str, Any], reason: str) -> None:
    out = timing()
    assert not out.message(Message("laps", record), NOW)
    assert out.stats[reason] == 1


def test_an_unknown_car_gives_no_event_and_is_counted() -> None:
    out = timing()
    assert not out.message(Message("laps", lap(car=99, _id=1, lap_duration=90.0)), NOW)
    assert out.stats["unknown_car"] == 1


def test_the_stored_race_has_no_holes() -> None:
    assert everything(race_records()).holes() == []


def test_missing_records_are_noticed_and_never_made_up() -> None:
    full = race_records()
    part = {t: list(rows) for t, rows in full.items()}
    part["laps"] = [r for r in full["laps"] if (r["driver_number"], r["lap_number"]) != (7, 8)]
    part["pit"] = [r for r in full["pit"] if r["driver_number"] != 12]
    part["stints"] = [
        r for r in full["stints"] if (r["driver_number"], r["stint_number"]) != (33, 2)
    ]
    out = everything(part)
    found = {(h.kind, h.driver_id, h.lap) for h in out.holes()}
    assert found == {
        ("lap", "ada_testa", 8),
        ("pit", "bo_borg", 5),
        ("stint", "cy_example", 7),
    }
    truth = content(everything(full).events)
    for event in out.events:
        known = truth.get(event.event_id)
        assert known is not None
        if content([event])[event.event_id] != known:
            assert QualityFlag.ESTIMATED in event.quality


def dated_early(records: Records) -> Records:
    """Every later stint one lap early, as OpenF1 has it for some races."""
    part = dict(records)
    part["stints"] = [
        {**r, "lap_start": r["lap_start"] - 1} if r["stint_number"] > 1 else r
        for r in records["stints"]
    ]
    return part


def stints_of(events: list[EventEnvelope]) -> dict[Any, EventEnvelope]:
    return {
        (e.driver_id, e.payload.stint_number): e
        for e in events
        if isinstance(e.payload, p.StintStarted)
    }


def test_early_stints_begin_when_the_car_leaves_the_pits() -> None:
    """The same events as with right source data, apart from the mark."""
    right, early = (
        stints_of(everything(r).events) for r in (race_records(), dated_early(race_records()))
    )
    assert right.keys() == early.keys()
    for key, event in early.items():
        assert (event.lap, event.event_time_utc, event.payload) == (
            right[key].lap,
            right[key].event_time_utc,
            right[key].payload,
        )
        marked = QualityFlag.STINT_LAP_CORRECTED in event.quality
        assert marked == (key[1] > 1)
        assert QualityFlag.STINT_LAP_CORRECTED not in right[key].quality


@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(order=st.randoms(use_true_random=False))
def test_early_stints_are_corrected_in_any_order_of_arrival(order: Any) -> None:
    records = dated_early(race_records(laps=7))
    messages = [
        Message(topic, {**row, "_id": n, "_key": f"{topic}{n}"})
        for n, (topic, row) in enumerate(((t, r) for t, rs in records.items() for r in rs), 1)
    ]
    order.shuffle(messages)
    out = timing()
    for message in messages:
        out.message(message, NOW)
    assert content(out.events) == content(everything(records).events)


def test_stints_outside_races_are_not_moved() -> None:
    """Out-laps of practice runs prove nothing about stints."""
    out = LiveTiming("2024-01-FP1", KEY, SessionType.FP1, CARS, START, EventMode.SIMULATED)
    records = dated_early(race_records())
    for topic, rows in records.items():
        out.snapshot(Snapshot(topic, tuple(rows), 0), NOW)
    assert stints_of(out.events)[("ada_testa", 2)].lap == 4


def test_of_stints_that_begin_together_only_the_last_counts() -> None:
    """Their order would otherwise be arbitrary: the state sorts equal times by event ID."""
    records = dict(race_records())
    empty = next(r for r in records["stints"] if (r["driver_number"], r["stint_number"]) == (7, 2))
    records["stints"] = [
        *(r for r in records["stints"] if r is not empty),
        {**empty, "compound": "SOFT", "lap_end": empty["lap_start"] - 1},
        {**empty, "stint_number": 3},
    ]
    found = stints_of(everything(records).events)
    assert ("ada_testa", 2) not in found
    assert found[("ada_testa", 3)].lap == 5


def test_stints_dated_one_lap_early_are_not_missing() -> None:
    assert everything(dated_early(race_records())).holes() == []


def test_a_stint_that_is_gone_is_noticed_among_early_ones() -> None:
    part = dated_early(race_records())
    part["stints"] = [
        r for r in part["stints"] if (r["driver_number"], r["stint_number"]) != (7, 2)
    ]
    found = {(h.kind, h.driver_id, h.lap) for h in everything(part).holes()}
    assert found == {("stint", "ada_testa", 5)}


def test_a_stint_after_a_red_flag_on_lap_one_is_not_missing() -> None:
    part = dict(race_records())
    part["laps"] = [
        {**r, "is_pit_out_lap": r["lap_number"] == 2} if r["driver_number"] == 7 else r
        for r in part["laps"]
    ]
    part["pit"] = [r for r in part["pit"] if r["driver_number"] != 7]
    part["stints"] = [
        {**r, "lap_start": 1} if r["driver_number"] == 7 else r for r in part["stints"]
    ]
    assert not [h for h in everything(part).holes() if h.kind == "stint"]


def test_early_stints_after_consecutive_stops_are_not_missing() -> None:
    """Melbourne 2025: three times through the pit lane behind the safety car."""
    part = dict(race_records())
    mine = [r for r in part["laps"] if r["driver_number"] == 7]
    stop = next(r for r in part["pit"] if r["driver_number"] == 7)
    stint = next(r for r in part["stints"] if r["driver_number"] == 7)
    part["laps"] = [r for r in part["laps"] if r["driver_number"] != 7] + [
        {**r, "is_pit_out_lap": r["lap_number"] in (3, 4, 5)} for r in mine
    ]
    part["pit"] = [r for r in part["pit"] if r["driver_number"] != 7] + [
        {
            **stop,
            "lap_number": n,
            "date": (
                datetime.fromisoformat(mine[n]["date_start"]) + timedelta(seconds=15)
            ).isoformat(),
        }
        for n in (2, 3, 4)
    ]
    part["stints"] = [r for r in part["stints"] if r["driver_number"] != 7] + [
        {**stint, "stint_number": n, "lap_start": a, "lap_end": b}
        for n, a, b in ((1, 1, 1), (2, 2, 2), (3, 3, 3), (4, 4, 10))
    ]
    out = everything(part)
    assert out.holes() == []
    found = stints_of(out.events)
    assert [found[("ada_testa", n)].lap for n in (1, 2, 3, 4)] == [1, 3, 4, 5]


def test_a_car_without_any_stint_is_noticed() -> None:
    part = dict(race_records())
    part["stints"] = [r for r in part["stints"] if r["driver_number"] != 7]
    part["pit"] = [r for r in part["pit"] if r["driver_number"] != 7]
    found = {(h.kind, h.driver_id, h.lap) for h in everything(part).holes()}
    assert found == {
        ("stint", "ada_testa", 1),
        ("stint", "ada_testa", 5),
        ("pit", "ada_testa", 4),
    }


def test_a_stint_missing_together_with_its_out_lap_is_noticed() -> None:
    part = dict(race_records())
    part["stints"] = [
        r for r in part["stints"] if (r["driver_number"], r["stint_number"]) != (7, 2)
    ]
    part["laps"] = [r for r in part["laps"] if (r["driver_number"], r["lap_number"]) != (7, 5)]
    found = {(h.kind, h.driver_id, h.lap) for h in everything(part).holes()}
    assert found == {("lap", "ada_testa", 5), ("stint", "ada_testa", 5)}


def test_first_receipt_time_is_kept_while_nothing_changes() -> None:
    out = timing()
    early = START + timedelta(minutes=5)
    out.message(Message("laps", lap(_id=1, lap_duration=90.0)), early)
    changes = out.message(Message("laps", lap(2, _id=2, lap_duration=90.0)), NOW)
    assert [e.lap for e in changes.changed] == [2]
    times: dict[int | None, datetime] = {e.lap: e.ingest_time_utc for e in out.events}
    assert times == {1: early, 2: NOW}


@pytest.mark.parametrize(
    "damage",
    [
        {"date_start": "2024-03-02T15:06:00"},
        {"date_start": "0001-01-01T00:00:00+00:00"},
        {"lap_duration": float("inf")},
        {"lap_duration": 1e12},
        {"duration_sector_3": float("nan")},
    ],
)
def test_impossible_values_are_refused_and_counted(damage: dict[str, Any]) -> None:
    out = timing()
    good = lap(1, lap_duration=90.0)
    assert not out.message(Message("laps", {**good, **damage, "_id": 1}), NOW)
    assert out.stats["invalid"] == 1
    stop = {
        "session_key": KEY,
        "driver_number": 7,
        "date": (START + timedelta(seconds=LAP_S + 20)).isoformat(),
        "lap_number": 1,
        "lane_duration": 24.0,
    }
    out.message(Message("pit", {**stop, "_id": 2}), NOW)
    assert laps_of(out.message(Message("laps", {**good, "_id": 3}), NOW))
