"""Live mode with a simulated feed: faults, feed health, advice, recording."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import polars as pl
import pytest

from apex.domain.enums import EventMode, SessionType
from apex.features.feed import LiveFeed, RaceFeed
from apex.features.laps import SessionContext, availability_order, pit_source_of
from apex.ingestion.live_events import TOPICS, LiveTiming, Message, Snapshot
from apex.streaming.advised_replay import AdviceListener, StoredRace, Subject
from apex.streaming.live_eval import SCENARIOS, evaluate_race, summarise
from apex.streaming.live_recording import Header, Recorder, read_header, read_inputs
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_session import (
    CHECK_EVERY,
    FetchFailed,
    Input,
    LinkChange,
    LiveSession,
    Wanted,
)
from apex.streaming.live_simulation import play_recording, simulate
from apex.streaming.live_simulator import Faults, SimulatedOpenF1, deliver, without
from tests.fakes.openf1_race import CARS, KEY, START, Records, race_records
from tests.unit.ingestion.test_live_events import everything

SESSION = "2024-01-R"
CONTEXT = SessionContext(SESSION, 2024, "bahrain", "R", {d: "team_x" for d in CARS.values()})
DRIVERS = sorted(CARS.values())


def session(mode: EventMode = EventMode.SIMULATED, **more: Any) -> LiveSession:
    timing = LiveTiming(SESSION, KEY, SessionType.R, CARS, START, mode)
    return LiveSession(timing, LiveFeed(CONTEXT, DRIVERS), **more)


def outcome(run: LiveSession) -> tuple[str, pl.DataFrame]:
    return run.feed.engine.state_hash(), run.feed.table()


def session_of(records: Records) -> str:
    """State hash of a replay of the records."""
    events = everything(records).events
    feed = RaceFeed(CONTEXT, DRIVERS, pit_source_of(events))
    for moment, batch in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        feed.apply(batch, moment)
    return feed.engine.state_hash()


def problems(run: LiveSession, kind: str) -> list[str]:
    return [e.problem.subject for e in run.health.entries if e.problem.kind == kind]


@pytest.fixture(scope="module")
def records() -> Records:
    return race_records()


@pytest.fixture(scope="module")
def server(records: Records) -> SimulatedOpenF1:
    return SimulatedOpenF1(records)


# The simulated server ---------------------------------------------------------


def test_the_server_publishes_nothing_before_it_happened(server: SimulatedOpenF1) -> None:
    for published in server.messages:
        record = published.message.record
        if published.message.topic == "laps" and record["lap_duration"] is not None:
            start = datetime.fromisoformat(record["date_start"])
            assert published.at >= start + timedelta(seconds=record["lap_duration"])
    numbers = [m.message.record["_id"] for m in server.messages]
    assert numbers == sorted(set(numbers))


def test_a_sector_longer_than_its_lap_does_not_undo_the_lap(records: Records) -> None:
    odd: Any = {t: [dict(r) for r in rows] for t, rows in records.items()}
    odd["laps"][2]["duration_sector_3"] = 99.0
    run = session()
    simulate(run, SimulatedOpenF1(odd), Faults())
    assert run.feed.engine.state_hash() == session_of(odd)


def test_a_query_returns_the_newest_versions_published_so_far(server: SimulatedOpenF1) -> None:
    half = START + timedelta(seconds=95)
    laps = {(r["driver_number"], r["lap_number"]): r for r in server.query("laps", half)}
    assert laps[(7, 1)]["lap_duration"] == 90.0
    assert laps[(7, 2)]["lap_duration"] is None
    assert (7, 3) not in laps
    assert "_id" not in laps[(7, 1)]


def test_faults_repeat_with_their_seed(server: SimulatedOpenF1) -> None:
    faults = Faults(4, delayed=0.5, max_delay_s=60.0, duplicated=0.2, lost=0.2)
    assert deliver(server, faults) == deliver(server, faults)
    assert deliver(server, faults) != deliver(server, replace(faults, seed=5))


# Faults -----------------------------------------------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_fault_is_survived(records: Records, scenario: str) -> None:
    race = StoredRace(everything(records).events, CONTEXT)
    row = evaluate_race(race, records, CARS, scenario, seed=3)
    assert row["made_up"] == 0
    assert row["unreported"] == []
    assert row["modes"] == ["simulated"]
    if scenario != "gone":
        assert row["same_state"]
        assert row["same_table"]
    assert summarise([row])[scenario]["races"] == 1


def test_lost_messages_are_fetched_without_flooding_the_server(server: SimulatedOpenF1) -> None:
    run = session()
    simulate(run, server, Faults(2, lost=0.3))
    assert run.busiest_minute <= 30


def test_a_connection_loss_is_reported_and_repaired(server: SimulatedOpenF1) -> None:
    run, clean = session(), session()
    result = simulate(run, server, Faults(outages=((300.0, 120.0),)))
    simulate(clean, server, Faults())
    assert outcome(run)[0] == outcome(clean)[0]
    assert problems(run, "connection")[1:] == ["connection"]
    assert run.stats["connection_losses"] == 1
    assert result.recovered_s == [1.0]


def test_a_failed_request_is_repeated() -> None:
    run = session()
    run.receive(LinkChange(True, "connected"), START)
    assert {w.topic for w in run.take_wanted()} == set(TOPICS)
    run.receive(FetchFailed("laps", "timeout"), START + timedelta(seconds=1))
    run.advance(START + timedelta(seconds=20))
    assert run.take_wanted() == []
    run.advance(START + timedelta(seconds=31))
    assert run.take_wanted() == [Wanted("laps", 0)]
    assert not run.link.caught_up


def test_everything_is_checked_again_regularly() -> None:
    run = session()
    run.receive(LinkChange(True, "connected"), START)
    for topic in TOPICS:
        run.receive(Snapshot(topic, (), 0), START + timedelta(seconds=1))
    run.take_wanted()
    assert run.link.caught_up
    run.advance(START + CHECK_EVERY + timedelta(seconds=1))
    assert {w.topic for w in run.take_wanted()} == set(TOPICS)


def test_a_normal_race_raises_no_alarm(server: SimulatedOpenF1) -> None:
    run = session()
    simulate(run, server, Faults())
    kinds = {e.problem.kind for e in run.health.entries}
    assert kinds == {"connection", "catching up"}
    assert run.health.current == []


def test_a_car_that_stops_is_reported_but_not_declared_out(records: Records) -> None:
    part: Any = {t: list(r) for t, r in records.items() if t != "session_result"}
    part["laps"] = [r for r in records["laps"] if r["driver_number"] != 40 or r["lap_number"] <= 2]
    run = session()
    simulate(run, SimulatedOpenF1(part), Faults())
    assert problems(run, "car") == ["dee_rookie"]
    assert run.feed.retired() == frozenset()


# Advice -------------------------------------------------------------------------


@dataclass
class FakeAdviser:
    """Notes whether it was asked for advice or told to withhold it."""

    total_laps: int = 10
    asked: list[Any] = field(default_factory=list)

    def car(self, feed: RaceFeed, driver: str, now: datetime, triggers: Any) -> Any:
        return ("advice", now, feed.engine.state_hash())

    def withhold(
        self,
        feed: RaceFeed,
        subject: str,
        team: str | None,
        cars: Any,
        now: datetime,
        triggers: Any,
        reason: str,
    ) -> Any:
        return ("withheld", now, reason)


def advised(found: list[Any], **more: Any) -> LiveSession:
    adviser: Any = FakeAdviser()
    listener = AdviceListener(adviser, [Subject(("ada_testa",))], found.append)
    run = session(listener=listener, **more)
    listener.gate = run.why_no_advice
    return run


def test_advice_is_given_about_three_seconds_after_the_line(server: SimulatedOpenF1) -> None:
    found: list[Any] = []
    simulate(advised(found), server, Faults())
    assert found[0][:2] == ("advice", START + timedelta(seconds=93))
    assert all(kind == "advice" for kind, *_ in found)


def test_no_advice_on_incomplete_data_of_our_car(records: Records) -> None:
    part: Any = dict(records)
    part["stints"] = [
        r for r in records["stints"] if (r["driver_number"], r["stint_number"]) != (7, 2)
    ]
    found: list[Any] = []
    simulate(advised(found), SimulatedOpenF1(part), Faults())
    reasons = {f[2] for f in found if f[0] == "withheld"}
    assert reasons == {"live data incomplete: stint ada_testa 5: out-lap without stint data"}


def test_no_advice_while_the_connection_is_down() -> None:
    run = session()
    run.advance(START - timedelta(seconds=1))
    assert "not connected yet" in str(run.why_no_advice(("ada_testa",)))
    run.receive(LinkChange(False, "cable"), START)
    run.advance(START + timedelta(seconds=1))
    assert run.why_no_advice(("ada_testa",)) == "live data interrupted: cable"
    run.receive(LinkChange(True, "back"), START + timedelta(seconds=2))
    run.advance(START + timedelta(seconds=3))
    assert "fetching" in str(run.why_no_advice(("ada_testa",)))


def test_old_data_is_never_good_enough(server: SimulatedOpenF1) -> None:
    run = session()
    run.receive(LinkChange(True, "connected"), server.begin)
    for delivery in deliver(server, Faults()):
        if delivery.arrival > START + timedelta(minutes=5):
            break
        run.receive(delivery.message, delivery.arrival)
    five = START + timedelta(minutes=5)
    for topic in TOPICS:
        run.receive(Snapshot(topic, tuple(server.query(topic, five)), run.timing.last_id), five)
    run.advance(five + timedelta(seconds=1))
    assert run.why_no_advice(("ada_testa",)) is None
    run.advance(START + timedelta(minutes=7))
    assert str(run.why_no_advice(("ada_testa",))).startswith("live data too old")


# Recording ------------------------------------------------------------------------


def header(mode: str = "simulated") -> Header:
    return Header(SESSION, KEY, mode, CARS, dict(CONTEXT.teams), "bahrain", START, START, "test")


def test_a_recording_gives_the_same_race_and_advice(
    server: SimulatedOpenF1, tmp_path: Path
) -> None:
    path = tmp_path / "a" / "run.jsonl.gz"
    first: list[Any] = []
    second: list[Any] = []
    faults = Faults(7, delayed=0.3, max_delay_s=60.0, lost=0.1, outages=((300.0, 60.0),))
    with Recorder(path, header()) as recorder:
        run = advised(first, record=recorder)
        simulate(run, server, faults)
    again = advised(second, mode=EventMode.REPLAY)
    assert play_recording(again, path) == recorder.inputs
    assert outcome(again)[0] == outcome(run)[0]
    assert second == first
    assert {e.mode for e in again.timing.events} == {EventMode.REPLAY}
    assert read_header(path) == header()


def test_every_input_survives_the_recording(tmp_path: Path) -> None:
    items: list[Input] = [
        LinkChange(True, "connected"),
        Message("laps", {"_id": 1, "x": None}),
        Snapshot("pit", ({"a": 1.5},), 1),
        FetchFailed("laps", "timeout"),
    ]
    path = tmp_path / "run.jsonl.gz"
    with Recorder(path, header()) as recorder:
        for k, item in enumerate(items):
            recorder(START + timedelta(seconds=k), item)
    assert [item for _, item in read_inputs(path)] == items
    with pytest.raises(FileExistsError):
        Recorder(path, header())


def test_a_recording_cut_off_by_a_crash_can_be_read(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl.gz"
    with Recorder(path, header()) as recorder:
        for k in range(1000):
            recorder(START + timedelta(seconds=k), FetchFailed("laps", str(k)))
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 2])
    assert 0 < len(list(read_inputs(path))) < 1000


# Real time ------------------------------------------------------------------------


def test_the_runner_survives_failing_requests_and_stops_after_the_race(
    server: SimulatedOpenF1,
) -> None:
    clock = SimpleNamespace(now=lambda: server.end + timedelta(hours=1))
    run = session()
    calls: list[str] = []

    def fetch(topic: str) -> Any:
        calls.append(topic)
        if topic == "weather":
            raise TimeoutError
        return server.query(topic, server.end)

    runner = LiveRunner(run, fetch, clock)
    state = {"up": False}

    def start() -> None:
        state["up"] = True
        runner.on_link(True, "connected", server.begin)
        for delivery in deliver(server, Faults()):
            topic, record = delivery.message.topic, dict(delivery.message.record)
            runner.on_record(topic, record, delivery.arrival)

    def stop() -> None:
        state["up"] = False

    runner.run(SimpleNamespace(start=start, stop=stop))
    assert run.feed.state.leader_laps == 10
    assert set(calls) == set(TOPICS)
    assert not state["up"]


def test_removed_records_stay_removed(records: Records) -> None:
    faults = Faults(1, missing=(("laps", 0.5),))
    kept = without(records, faults)
    assert 0 < len(kept["laps"]) < len(records["laps"])
    assert len(kept["pit"]) == len(records["pit"])
