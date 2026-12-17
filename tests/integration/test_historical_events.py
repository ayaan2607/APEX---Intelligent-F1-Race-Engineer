"""Historical event generation and replay against fake OpenF1 timing in a scratch database."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, func, select, text, update

from apex.domain.enums import QualityFlag
from apex.domain.events import EventEnvelope
from apex.domain.events.types import EventType
from apex.ingestion.historical_events import (
    EventBuildConfig,
    EventBuildSummary,
    build_events,
    event_log_lines,
    format_event_log,
)
from apex.storage import schema
from apex.storage.repositories.event_log import (
    EventLogIntegrityError,
    events_sha256,
    load_session_events,
)
from apex.streaming.replay import check_order_independence, replay_session
from tests.integration.test_openf1_ingest import Harness, _truncate_all

pytestmark = pytest.mark.integration

RACE = "2024-01-R"


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


@pytest.fixture
def loaded(engine: Engine, tmp_path: Path) -> Harness:
    harness = Harness(engine, tmp_path / "raw")
    assert harness.run().status == "succeeded"
    return harness


def _build(harness: Harness, refresh: bool = False) -> EventBuildSummary:
    harness.clock.advance(timedelta(minutes=1))
    return build_events(
        harness.engine, EventBuildConfig(seasons=(2024,), refresh=refresh), harness.clock
    )


def _issue_rules(harness: Harness, run_id: str) -> Counter[str]:
    return Counter(i["rule"] for i in harness.issues(run_id))


def test_events_are_generated_for_every_openf1_session(loaded: Harness) -> None:
    summary = _build(loaded)

    assert summary.status == "succeeded", loaded.issues(summary.run_id)
    assert summary.stats["sessions_generated"] == 10
    assert loaded.count(schema.event_log_session) == 10
    with loaded.engine.connect() as connection:
        events = load_session_events(connection, RACE)
    # Race: 3 cars, car 33 one lap down -> 8 laps; one stop each (entry + exit);
    # two stints each; two race-control messages; two weather samples.
    assert Counter(e.event_type for e in events) == {
        EventType.LAP_COMPLETED: 8,
        EventType.PIT_ENTRY: 3,
        EventType.PIT_EXIT: 3,
        EventType.STINT_STARTED: 6,
        EventType.RACE_CONTROL_MESSAGE: 2,
        EventType.WEATHER_OBSERVED: 2,
    }
    manifest = loaded.rows(schema.event_log_session, session_id=RACE)[0]
    assert manifest["event_count"] == len(events)
    assert manifest["events_sha256"] == events_sha256(events)
    assert all(e.mode == "replay" for e in events)
    assert all(e.available_at_utc >= e.event_time_utc for e in events)
    rows = loaded.rows(schema.event_log, session_id=RACE)
    assert {str(r["ingestion_run_id"]) for r in rows} == {summary.run_id}


def test_placement_rules_and_unknowns(loaded: Harness) -> None:
    _build(loaded)
    with loaded.engine.connect() as connection:
        events = load_session_events(connection, RACE)
        start: datetime | None = (
            connection.execute(
                select(schema.lap.c.start_utc).where(
                    schema.lap.c.session_id == RACE, schema.lap.c.lap_number == 1
                )
            )
            .scalars()
            .first()
        )
    assert start is not None
    by_type: dict[EventType, list[EventEnvelope]] = {}
    for event in events:
        by_type.setdefault(event.event_type, []).append(event)

    pit_exit = by_type[EventType.PIT_EXIT][0]
    pit_entry = next(e for e in by_type[EventType.PIT_ENTRY] if e.driver_id == pit_exit.driver_id)
    assert pit_exit.event_time_utc - pit_entry.event_time_utc == timedelta(seconds=22.5)
    assert QualityFlag.ESTIMATED in pit_entry.quality
    assert QualityFlag.ESTIMATED not in pit_exit.quality

    lap = next(e for e in by_type[EventType.LAP_COMPLETED] if e.lap == 1)
    assert lap.event_time_utc == start + timedelta(seconds=90.5)
    assert lap.payload.unknown_reasons["is_pit_in_lap"] == "not_provided_by_source"
    assert lap.payload.unknown_reasons["position"] == "not_provided_by_source"

    second = next(
        e
        for e in by_type[EventType.STINT_STARTED]
        if e.driver_id == pit_exit.driver_id and e.lap == 2
    )
    assert second.event_time_utc == pit_exit.event_time_utc
    assert second.payload.unknown_reasons["is_new_set"] == "not_provided_by_source"


def test_rerun_writes_nothing(loaded: Harness) -> None:
    first = _build(loaded)
    before = loaded.rows(schema.event_log_session)
    second = _build(loaded)

    assert second.stats["sessions_unchanged"] == 10
    assert second.stats.get("sessions_generated", 0) == 0
    assert loaded.rows(schema.event_log_session) == before
    runs = {str(r["ingestion_run_id"]) for r in loaded.rows(schema.event_log)}
    assert runs == {first.run_id}


def test_changed_timing_is_reported_and_replaced_only_on_refresh(loaded: Harness) -> None:
    _build(loaded)
    old = loaded.rows(schema.event_log_session, session_id=RACE)[0]["events_sha256"]
    with loaded.engine.begin() as connection:
        connection.execute(
            update(schema.lap)
            .where(schema.lap.c.session_id == RACE, schema.lap.c.lap_number == 3)
            .values(lap_time_s=91.0)
        )

    kept = _build(loaded)
    assert kept.stats["sessions_outdated"] == 1
    assert _issue_rules(loaded, kept.run_id)["event_log_outdated"] == 1
    assert loaded.rows(schema.event_log_session, session_id=RACE)[0]["events_sha256"] == old

    replaced = _build(loaded, refresh=True)
    assert replaced.stats["sessions_generated"] == 1
    assert replaced.stats["events_replaced"] > 0
    new = loaded.rows(schema.event_log_session, session_id=RACE)[0]
    assert new["events_sha256"] != old
    assert loaded.count(schema.event_log, session_id=RACE) == new["event_count"]


def test_penalties_come_from_race_control_messages(loaded: Harness) -> None:
    entry = loaded.rows(schema.session_entry, session_id=RACE)[0]
    car, driver = entry["car_number"], entry["driver_id"]
    sample = loaded.rows(schema.race_control_message, session_id=RACE)[0]
    texts = (
        f"FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR {car} (AAA) - UNSAFE RELEASE",
        f"FIA STEWARDS: PENALTY SERVED - 5 SECOND TIME PENALTY FOR CAR {car} (AAA) - X",
        "FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR 98 (ZZZ) - NOT ENTERED",
        f"FIA STEWARDS: 3 PLACE GRID PENALTY FOR CAR {car} (AAA) - IMPEDING",
    )
    with loaded.engine.begin() as connection:
        for k, message in enumerate(texts, start=1):
            row = {
                **sample,
                "message_id": uuid4(),
                "time_utc": sample["time_utc"] + timedelta(seconds=k),
                "message": message,
            }
            connection.execute(schema.race_control_message.insert().values(**row))
    _build(loaded)

    with loaded.engine.connect() as connection:
        events = load_session_events(connection, RACE)
    issued = [e for e in events if e.event_type is EventType.PENALTY_ISSUED]
    served = [e for e in events if e.event_type is EventType.PENALTY_SERVED]
    assert [(e.driver_id, e.payload.seconds, e.payload.reason) for e in issued] == [  # type: ignore[union-attr]
        (driver, 5, "UNSAFE RELEASE")
    ]
    assert [e.driver_id for e in served] == [driver]
    findings = loaded.rows(schema.event_log_session, session_id=RACE)[0]["findings"]
    assert findings["penalty_unknown_car"] == 1
    assert findings["penalty_not_read"] == 1


def test_stints_dated_one_lap_early_are_corrected_and_counted(loaded: Harness) -> None:
    """The source value stays in ``timing.stint``."""
    right = {}
    _build(loaded)
    with loaded.engine.connect() as connection:
        for event in load_session_events(connection, RACE):
            right[event.event_id] = (event.lap, event.event_time_utc, event.payload)
    later = (schema.stint.c.session_id == RACE, schema.stint.c.stint_number > 1)
    with loaded.engine.begin() as connection:
        rows = connection.execute(
            select(schema.stint.c.driver_id, schema.stint.c.lap_start).where(*later)
        )
        given = {str(row.driver_id): int(row.lap_start) for row in rows}
        connection.execute(
            update(schema.stint).where(*later).values(lap_start=schema.stint.c.lap_start - 1)
        )
    summary = _build(loaded, refresh=True)

    with loaded.engine.connect() as connection:
        events = load_session_events(connection, RACE)
    assert {e.event_id: (e.lap, e.event_time_utc, e.payload) for e in events} == right
    marked = [e for e in events if QualityFlag.STINT_LAP_CORRECTED in e.quality]
    assert {(e.event_type, e.lap) for e in marked} == {
        (EventType.STINT_STARTED, lap) for lap in given.values()
    }
    findings = loaded.rows(schema.event_log_session, session_id=RACE)[0]["findings"]
    assert findings["stint_lap_corrected"] == len(given)
    assert _issue_rules(loaded, summary.run_id)["stint_lap_corrected"] == 1
    stored = loaded.rows(schema.stint, session_id=RACE, stint_number=2)
    assert {r["driver_id"]: r["lap_start"] + 1 for r in stored} == given


def test_a_stint_no_out_lap_supports_is_kept_and_counted(loaded: Harness) -> None:
    with loaded.engine.begin() as connection:
        connection.execute(schema.pit_stop.delete().where(schema.pit_stop.c.session_id == RACE))
        connection.execute(
            update(schema.lap).where(schema.lap.c.session_id == RACE).values(is_pit_out_lap=False)
        )
    _build(loaded)
    findings = loaded.rows(schema.event_log_session, session_id=RACE)[0]["findings"]
    assert findings["stint_lap_doubtful"] == 3
    assert "stint_lap_corrected" not in findings


def test_a_modified_payload_is_rejected_on_read(loaded: Harness) -> None:
    _build(loaded)
    with loaded.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE live.event_log SET payload = jsonb_set(payload, '{lap_time_ms}', '1') "
                "WHERE session_id = :s AND event_type = 'lap_completed' AND lap = 1"
            ),
            {"s": RACE},
        )
    with loaded.engine.connect() as connection, pytest.raises(EventLogIntegrityError):
        load_session_events(connection, RACE)


def test_replay_is_recorded_and_independent_of_delivery(loaded: Harness) -> None:
    _build(loaded)

    result = replay_session(loaded.engine, RACE, loaded.clock)
    ordered, delayed = check_order_independence(loaded.engine, RACE, loaded.clock, seed=7)

    assert result.gap_monitor
    assert ordered.final_state_hash == delayed.final_state_hash
    assert delayed.arrival_order.startswith("delayed:7:")
    runs = loaded.rows(schema.replay_run, session_id=RACE)
    assert len(runs) == 1
    run = runs[0]
    assert run["final_state_hash"] == result.final_state_hash
    assert run["events_sha256"] == result.events_sha256
    assert run["final_seq"] == result.final_seq
    assert [c["state_hash"] for c in run["checkpoints"]] == [
        c.state_hash for c in result.checkpoints
    ]
    lines = event_log_lines(loaded.engine, 2024)
    assert len(lines) == 10
    report = format_event_log(2024, lines)
    assert result.final_state_hash[:12] in report
    assert "not replayed" in report


def test_sessions_without_openf1_timing_are_reported(loaded: Harness) -> None:
    summary = _build(loaded)
    with loaded.engine.connect() as connection:
        sessions = connection.execute(
            select(func.count())
            .select_from(schema.session)
            .where(schema.session.c.session_id.like("2024-%"))
        ).scalar_one()
    assert summary.stats["sessions_selected"] == sessions
    assert _issue_rules(loaded, summary.run_id)["no_openf1_timing"] == sessions - 10
