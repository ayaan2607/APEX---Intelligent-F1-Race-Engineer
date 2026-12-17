"""Stored live runs, and finding a live session, against a scratch database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from apex.core.rate_limit import RateLimit, RateLimiter
from apex.domain.enums import SessionType
from apex.ingestion.live_events import Message
from apex.ingestion.live_setup import LiveTarget, NotLiveError, live_target
from apex.sources.http import PoliteHttpClient
from apex.sources.openf1.client import OpenF1Client
from apex.storage import schema
from apex.storage.repositories.live_runs import EventWriter, start_run, update_run
from apex.storage.repositories.run_boards import latest_runs
from tests.fakes.openf1 import BASE_URL
from tests.fakes.openf1_race import CARS
from tests.integration.test_openf1_ingest import Harness, _truncate_all
from tests.unit.core.test_rate_limit import FakeSleeper
from tests.unit.ingestion.test_live_events import lap, timing

pytestmark = pytest.mark.integration

RACE = "2024-01-R"
NOW = datetime(2024, 3, 2, 15, 30, tzinfo=UTC)


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    return Harness(engine, tmp_path / "raw")


def target(harness: Harness, now: datetime, event_id: str = "2024-01") -> LiveTarget:
    http = PoliteHttpClient(
        base_url=BASE_URL,
        user_agent="APEX-Test/1.0",
        limiter=RateLimiter(
            [RateLimit(3, timedelta(seconds=1))], harness.clock, FakeSleeper(harness.clock)
        ),
        clock=harness.clock,
        transport=harness.fake.transport(),
    )
    client = OpenF1Client(lambda path, q: http.get(path, q, accept_status=frozenset({404})))
    try:
        return live_target(harness.engine, client, event_id, SessionType.R, now)
    finally:
        http.close()


def test_the_live_session_and_its_entries_are_found(harness: Harness) -> None:
    found = target(harness, NOW)
    assert (found.session_key, found.context.session_id) == (9105, RACE)
    assert sorted(found.numbers) == [7, 12, 33]
    assert set(found.context.teams) == set(found.numbers.values())


def test_a_past_or_future_session_is_never_followed_as_live(harness: Harness) -> None:
    start, end = datetime(2024, 3, 2, 15, tzinfo=UTC), datetime(2024, 3, 2, 17, tzinfo=UTC)
    margin, second = timedelta(minutes=30), timedelta(seconds=1)
    target(harness, start - margin)
    target(harness, end + margin)
    for moment in (
        start - margin - second,
        end + margin + second,
        datetime(2026, 12, 16, tzinfo=UTC),
    ):
        with pytest.raises(NotLiveError, match="not live now"):
            target(harness, moment)


def test_an_unknown_event_is_refused(harness: Harness) -> None:
    with pytest.raises(LookupError, match="not in the schedule"):
        target(harness, NOW, "2024-77")


def test_a_run_and_its_changes_are_stored(harness: Harness) -> None:
    engine, run_id = harness.engine, uuid4()
    start_run(
        engine,
        {
            "run_id": run_id,
            "session_id": RACE,
            "mode": "simulated",
            "provider_session_key": 9105,
            "faults": "lost, seed 1",
            "started_at": NOW,
            "code_version": "test",
        },
    )
    live = timing()
    writer = EventWriter(engine, run_id)
    record = lap(_id=1, _key="a", lap_duration=90.0)
    first = live.message(Message("laps", record), NOW)
    writer.add(first.changed, first.withdrawn, NOW)
    moved = {**record, "_id": 2, "lap_number": 2}
    second = live.message(Message("laps", moved), NOW)
    writer.add(second.changed, second.withdrawn, NOW)
    writer.flush()
    writer.flush()
    table = schema.live_event
    with engine.connect() as connection:
        rows = connection.execute(select(table).order_by(table.c.seq)).all()
    assert [r.seq for r in rows] == [1, 2, 3]
    assert sorted(r.change for r in rows) == ["received", "received", "withdrawn"]
    assert rows[0].driver_id == CARS[7]
    assert writer.written == 3

    update_run(engine, run_id, {"finished_at": NOW, "stats": {"messages": 2}})
    (stored,) = latest_runs(engine, 5, RACE)
    assert (stored["run_id"], stored["stats"]) == (run_id, {"messages": 2})
    assert latest_runs(engine, 5, "2024-02-R") == []
    with pytest.raises(DBAPIError, match="never rewritten"), engine.begin() as connection:
        connection.execute(text("UPDATE live.live_event SET lap = 9"))


def test_a_run_with_made_up_faults_cannot_be_stored_as_live(harness: Harness) -> None:
    with pytest.raises(IntegrityError, match="live_has_no_faults"):
        start_run(
            harness.engine,
            {
                "run_id": uuid4(),
                "session_id": RACE,
                "mode": "live",
                "provider_session_key": 9105,
                "faults": "lost",
                "started_at": NOW,
                "code_version": "test",
            },
        )
