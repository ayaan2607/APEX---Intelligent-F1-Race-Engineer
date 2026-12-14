"""Missing-event detection."""

from datetime import datetime, timedelta

from apex.domain.enums import SessionPhase
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.racestate.engine import EngineConfig, RaceStateEngine
from apex.racestate.gaps import CadenceMonitor, StreamExpectation
from apex.racestate.reducer import apply
from apex.racestate.state import RaceState, initial_state
from tests.unit.racestate.factory import SESSION, T0, event, lap, race_control, weather

LAPS = StreamExpectation("openf1/laps", timedelta(minutes=4), per_driver=True)
WEATHER = StreamExpectation("openf1/weather", timedelta(minutes=3))


def s(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def started(*events: EventEnvelope) -> RaceState:
    state = initial_state(SESSION, ["driver_a", "driver_b"])
    for item in (race_control(s(0), "SESSION STARTED", category="SessionStatus"), *events):
        state, _ = apply(state, item)
    return state


def test_no_gaps_before_the_session_runs() -> None:
    monitor = CadenceMonitor((LAPS, WEATHER))
    assert monitor.check(initial_state(SESSION, ["driver_a"]), s(3600)) == []


def test_silent_car_and_stream_are_reported_once_at_a_deterministic_time() -> None:
    state = started(lap("driver_a", 1, s(90)), lap("driver_b", 1, s(91)), weather(s(60)))
    monitor = CadenceMonitor((LAPS, WEATHER))
    assert monitor.check(state, s(200)) == []
    gaps = monitor.check(state, s(400))
    assert [(g.payload.stream, g.payload.affected_driver_id) for g in gaps] == [  # type: ignore[union-attr]
        ("openf1/weather", None),
        ("openf1/laps", "driver_a"),
        ("openf1/laps", "driver_b"),
    ]
    assert gaps[1].event_time_utc == s(90 + 240)
    assert gaps[1].payload.last_seen_utc == s(90)  # type: ignore[union-attr]
    assert monitor.check(state, s(500)) == []
    again = CadenceMonitor((LAPS, WEATHER)).check(state, s(900))
    assert [g.event_id for g in again] == [g.event_id for g in gaps]


def test_retired_cars_and_red_flags_are_not_gaps() -> None:
    retired = event(p.CarRetired(reason="engine"), s(100), endpoint="results", driver="driver_b")
    state = started(lap("driver_a", 1, s(90)), lap("driver_b", 1, s(91)), retired)
    monitor = CadenceMonitor((LAPS,))
    assert [g.payload.affected_driver_id for g in monitor.check(state, s(400))] == ["driver_a"]  # type: ignore[union-attr]
    red, _ = apply(state, race_control(s(120), "RED FLAG", flag="RED", scope="Track"))
    assert CadenceMonitor((LAPS,)).check(red, s(2000)) == []
    restarted, _ = apply(red, race_control(s(1800), "SESSION STARTED", category="SessionStatus"))
    assert restarted.session_phase.value is SessionPhase.STARTED  # type: ignore[union-attr]
    gaps = CadenceMonitor((LAPS,)).check(restarted, s(2100))
    assert [g.event_time_utc for g in gaps] == [s(1800 + 240)]


def test_engine_ingests_gap_events_into_the_state() -> None:
    engine = RaceStateEngine(
        initial_state(SESSION, ["driver_a"]), EngineConfig(lateness=timedelta(0))
    )
    for item in (
        race_control(s(0), "SESSION STARTED", category="SessionStatus"),
        lap("driver_a", 1, s(90)),
    ):
        engine.ingest(item)
    engine.flush()
    engine.check_gaps(CadenceMonitor((LAPS,)), s(400))
    engine.flush()
    (gap,) = engine.state.data_gaps
    assert gap.affected_driver_id == "driver_a"
    assert gap.detector == "cadence_v1"
    assert engine.stats["data_gaps"] == 1


def test_a_silence_is_reported_once_across_track_status_changes() -> None:
    state = started(lap("driver_a", 1, s(90)), lap("driver_b", 1, s(91)))
    monitor = CadenceMonitor((LAPS,))
    state, _ = apply(state, lap("driver_b", 2, s(181)))
    first = monitor.check(state, s(400))
    assert [g.payload.affected_driver_id for g in first] == ["driver_a"]  # type: ignore[union-attr]
    sc, _ = apply(state, race_control(s(450), "SAFETY CAR DEPLOYED", category="SafetyCar"))
    green, _ = apply(sc, race_control(s(600), "TRACK CLEAR", flag="CLEAR", scope="Track"))
    assert [g.payload.affected_driver_id for g in monitor.check(green, s(1200))] == ["driver_b"]  # type: ignore[union-attr]
