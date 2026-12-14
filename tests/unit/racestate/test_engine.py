"""The race-state engine: buffering, duplicates, conflicts, late events, snapshots."""

from datetime import datetime, timedelta

import pytest

from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.racestate.engine import (
    ConflictingDuplicate,
    DuplicateDropped,
    EngineConfig,
    RaceStateEngine,
    StateRevised,
    StateUpdate,
    order_key,
)
from apex.racestate.reducer import apply
from apex.racestate.state import initial_state, state_hash
from tests.unit.racestate.factory import SESSION, T0, event, lap, race_control, synthetic_race


def s(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def engine(lateness: float = 0, **kwargs: object) -> RaceStateEngine:
    config = EngineConfig(lateness=timedelta(seconds=lateness), **kwargs)  # type: ignore[arg-type]
    return RaceStateEngine(initial_state(SESSION, ["driver_a", "driver_b"]), config)


def reference_hash(events: list[EventEnvelope]) -> str:
    state = initial_state(SESSION, ["driver_a", "driver_b"])
    for item in sorted(events, key=order_key):
        state, _ = apply(state, item)
    return state_hash(state)


def test_events_wait_for_the_watermark_then_apply_in_order() -> None:
    eng = engine(lateness=10)
    assert eng.ingest(lap("driver_a", 1, s(90))) == []
    assert eng.buffered == 1
    outputs = eng.ingest(lap("driver_a", 2, s(101)))
    assert [type(o) for o in outputs] == [StateUpdate]
    assert outputs[0].seq == 1  # type: ignore[union-attr]
    assert eng.state.cars["driver_a"].laps_completed == 1
    eng.flush()
    assert eng.state.cars["driver_a"].laps_completed == 2
    assert eng.buffered == 0


def test_a_slow_source_holds_back_release_until_it_goes_idle() -> None:
    eng = engine(lateness=0, idle_source_after=timedelta(seconds=60))
    eng.ingest(race_control(s(10), "TRACK CLEAR", flag="CLEAR", scope="Track"))
    eng.ingest(lap("driver_a", 1, s(20)))
    eng.ingest(lap("driver_a", 2, s(50)))
    assert eng.state.seq == 1  # race control at 10 s holds laps back
    eng.ingest(lap("driver_a", 3, s(80)))
    assert eng.state.seq == 4  # race control is now idle (> 60 s behind)


def test_exact_duplicate_is_dropped() -> None:
    eng = engine()
    item = lap("driver_a", 1, s(90))
    eng.ingest(item)
    outputs = eng.ingest(item.model_copy(update={"ingest_time_utc": s(10_000)}))
    assert outputs == [DuplicateDropped(event_id=item.event_id)]
    eng.flush()
    assert eng.state.seq == 1
    assert eng.stats["duplicates_dropped"] == 1


@pytest.mark.parametrize("correction_first", [False, True])
def test_conflicting_duplicate_keeps_the_later_version_in_any_order(
    correction_first: bool,
) -> None:
    original = lap("driver_a", 1, s(90), 90_000)
    correction = lap("driver_a", 1, s(90), 90_500, delay=timedelta(minutes=5))
    assert original.event_id == correction.event_id
    eng = engine()
    first, second = (correction, original) if correction_first else (original, correction)
    eng.ingest(first)
    eng.flush()
    outputs = eng.ingest(second)
    conflict = next(o for o in outputs if isinstance(o, ConflictingDuplicate))
    assert conflict.kept_available_at_utc == correction.available_at_utc
    revised = [o for o in outputs if isinstance(o, StateRevised)]
    assert bool(revised) is not correction_first
    eng.flush()
    assert eng.state.cars["driver_a"].last_lap_time_ms.value == 90_500  # type: ignore[union-attr]
    assert eng.state.seq == 1
    assert eng.state_hash() == reference_hash([correction])


def test_late_event_is_inserted_and_the_state_rebuilt() -> None:
    eng = engine(snapshot_every=1)
    for number, at in ((1, 90), (2, 180), (3, 270)):
        eng.ingest(lap("driver_a", number, s(at)))
    eng.flush()
    late = lap("driver_b", 1, s(95))
    outputs = eng.ingest(late)
    (revised,) = outputs
    assert isinstance(revised, StateRevised)
    assert revised.reason == "late_event"
    assert revised.position == 2
    assert revised.reapplied == 3
    assert [e.event_id for e in eng.history][1] == late.event_id
    assert eng.state.cars["driver_b"].order_at_line.value == 2  # type: ignore[union-attr]
    assert eng.state_hash() == reference_hash(
        [lap("driver_a", n, s(t)) for n, t in ((1, 90), (2, 180), (3, 270))] + [late]
    )


def test_state_at_rebuilds_any_earlier_point() -> None:
    events = synthetic_race(seed=3)
    eng = RaceStateEngine(initial_state(SESSION), EngineConfig(snapshot_every=7))
    for item in events:
        eng.ingest(item)
    eng.flush()
    state = initial_state(SESSION)
    for seq, item in enumerate(eng.history, start=1):
        state, _ = apply(state, item)
        if seq % 9 == 0:
            assert state_hash(eng.state_at(seq)) == state_hash(state)
    with pytest.raises(ValueError, match="outside"):
        eng.state_at(len(eng.history) + 1)


def test_checkpoints_follow_leader_laps_and_track_status() -> None:
    eng = RaceStateEngine(initial_state(SESSION), EngineConfig(snapshot_every=10_000))
    for item in synthetic_race(seed=1, laps=5):
        eng.ingest(item)
    eng.flush()
    checkpoints = eng.checkpoints()
    assert checkpoints[0].seq == 0
    laps = [c.leader_laps for c in checkpoints]
    assert laps == sorted(laps)
    assert set(range(1, 6)) <= set(laps)
    assert checkpoints[-1].seq <= eng.state.seq


def test_event_of_another_session_is_rejected() -> None:
    eng = RaceStateEngine(initial_state("2024-02-R"))
    with pytest.raises(ValueError, match="sent to 2024-02-R"):
        eng.ingest(lap("driver_a", 1, s(90)))


def test_config_is_validated() -> None:
    with pytest.raises(ValueError, match="lateness"):
        EngineConfig(lateness=timedelta(seconds=-1))
    with pytest.raises(ValueError, match="snapshot_every"):
        EngineConfig(snapshot_every=0)


def test_heartbeat_moves_the_watermark_without_changing_the_state() -> None:
    eng = engine(lateness=5)
    eng.ingest(lap("driver_a", 1, s(90)))
    beat = event(p.Heartbeat(), s(100), endpoint="laps")
    outputs = eng.ingest(beat)
    assert [o.event_type for o in outputs if isinstance(o, StateUpdate)] == ["lap_completed"]


def test_advancing_the_clock_releases_events_during_a_quiet_period() -> None:
    eng = engine(lateness=10)
    eng.ingest(lap("driver_a", 1, s(90)))
    eng.ingest(race_control(s(95), "TRACK CLEAR", flag="CLEAR", scope="Track"))
    assert eng.state.seq == 0
    assert eng.advance_clock(s(99)) == []
    (update,) = eng.advance_clock(s(101))
    assert isinstance(update, StateUpdate)
    assert eng.state.cars["driver_a"].laps_completed == 1
    assert eng.buffered == 1
