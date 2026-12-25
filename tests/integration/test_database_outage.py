"""A run on a feed goes on while the database is unreachable (Milestone 38, scratch database)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, event, select
from sqlalchemy.exc import IntegrityError, OperationalError

from apex.core.settings import Settings
from apex.domain.enums import EventMode
from apex.features.laps import SessionContext
from apex.ingestion.live_setup import LiveTarget
from apex.storage import schema
from apex.storage.repositories.live_advice import ChangeWriter, load_alerts, load_statuses
from apex.storage.repositories.run_boards import latest_runs
from apex.streaming import advised_run
from apex.streaming.advised_run import FeedRun, RunRequest
from apex.streaming.live_simulation import simulate
from apex.streaming.live_simulator import Faults, SimulatedOpenF1
from apex.streaming.workers import InRaceTime
from tests.fakes.advice import FakeAdviser
from tests.fakes.openf1_race import CARS, KEY, START, race_records
from tests.integration.test_live_storage import RACE
from tests.integration.test_live_storage import engine as engine
from tests.integration.test_live_storage import harness as harness
from tests.integration.test_openf1_ingest import Harness

pytestmark = pytest.mark.integration


class Database:
    """The scratch database, which can be cut off."""

    def __init__(self, engine: Engine) -> None:
        self.engine, self.gone, self.refused = engine, False, 0
        event.listen(engine, "before_cursor_execute", self.check)

    def check(self, *_: Any) -> None:
        if self.gone:
            self.refused += 1
            raise OperationalError("", {}, Exception("server closed the connection"))


@pytest.fixture
def database(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    adviser = FakeAdviser(plan=lambda lap: ((lap + 1, "hard"),) if lap == 3 else ())
    adviser.start_helper = adviser.close = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(advised_run, "load_adviser", lambda *_: adviser)
    monkeypatch.setattr(advised_run, "RETRY_EVERY_S", 0.02)
    monkeypatch.setattr(advised_run, "SHOW_EVERY_S", 0.02)
    out = Database(harness.engine)
    yield out
    event.remove(out.engine, "before_cursor_execute", out.check)


def ran(
    database: Database, harness: Harness, tmp_path: Path, step: Callable[[FeedRun], None]
) -> FeedRun:
    """A whole race with advice for one car; ``step`` is called before every message."""
    context = SessionContext(RACE, 2024, "sakhir", "R", dict.fromkeys(CARS.values(), "team_x"))
    run = FeedRun(
        database.engine,
        Settings(data_dir=tmp_path),
        RunRequest("2024-01", driver_id=CARS[7], from_lap=2),
        EventMode.SIMULATED,
        LiveTarget(KEY, context, CARS, START, None),
        harness.clock,
        InRaceTime(timedelta(seconds=4)),
    )

    def pace(_: datetime) -> None:
        step(run)
        run.step()

    try:
        simulate(run.session, SimulatedOpenF1(race_records()), Faults(), pace)
        run.close()
    finally:
        run._over.set()
        if run.recorder is not None:
            run.recorder.__exit__()
    return run


def leader(run: FeedRun) -> int:
    return run.feed.state.leader_laps or 0


def stored(database: Database, run: FeedRun) -> dict[str, list[Any]]:
    """Everything stored about the race, without what differs from run to run."""
    given, events = schema.recommendation.c, schema.live_event.c
    with database.engine.connect() as connection:
        advice = connection.execute(
            select(given.lap, given.action, given.moment_utc)
            .where(given.run_id == run.run_id)
            .order_by(given.moment_utc)
        ).all()
        changes = connection.execute(
            select(events.seq, events.change, events.event_id, events.received_at)
            .where(events.run_id == run.run_id)
            .order_by(events.seq)
        ).all()
    alerts = load_alerts(database.engine, run.run_id)
    return {
        "advice": list(advice),
        "events": list(changes),
        "alerts": [(a["kind"], a["lap"], a["at"], a["ended_at"]) for a in alerts],
        "statuses": [(s["status"], s["at"]) for s in load_statuses(database.engine, run.run_id)],
    }


def test_nothing_is_lost_in_an_outage(
    database: Database, harness: Harness, tmp_path: Path
) -> None:
    whole = stored(database, ran(database, harness, tmp_path / "a", lambda _: None))
    assert all(whole.values())

    def cut(run: FeedRun) -> None:
        database.gone = 3 <= leader(run) < 6

    run = ran(database, harness, tmp_path / "b", cut)
    assert database.refused > 0
    assert stored(database, run) == whole
    (latest,) = [r for r in latest_runs(database.engine, 5) if r["run_id"] == run.run_id]
    assert latest["stats"]["ended"] == "completed"
    assert latest["stats"]["database_outages"] == run.outages == 1


def test_the_end_waits_for_the_database(
    database: Database, harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited = []

    def cut(run: FeedRun) -> None:
        database.gone = leader(run) >= 8

    def back(seconds: float) -> None:
        waited.append(seconds)
        database.gone = False

    monkeypatch.setattr("apex.streaming.advised_run.time.sleep", back)
    run = ran(database, harness, tmp_path, cut)
    assert waited
    assert len(stored(database, run)["events"]) == run._writer.written > 0
    assert latest_runs(database.engine, 1)[0]["stats"]["ended"] == "completed"


def test_an_end_without_the_database_is_an_error_after_a_while(
    database: Database, harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(advised_run, "GIVE_UP_AFTER_S", 0.3)

    def cut(run: FeedRun) -> None:
        database.gone = leader(run) >= 8

    with pytest.raises(OperationalError):
        ran(database, harness, tmp_path, cut)
    database.gone = False


def test_a_refused_row_is_still_an_error(
    database: Database, harness: Harness, tmp_path: Path
) -> None:
    def spoil(run: FeedRun) -> None:
        if run._writer._rows:
            run._writer._rows[0]["change"] = "nonsense"

    with pytest.raises(IntegrityError):
        ran(database, harness, tmp_path, spoil)


def test_changes_are_kept_until_they_are_written(database: Database) -> None:
    writer = ChangeWriter(database.engine, uuid4())
    writer.add_status({})
    database.gone = True
    with pytest.raises(OperationalError):
        writer.flush()
    database.gone = False
    assert len(writer._rows) == 1
