"""Milestone 6 acceptance: the final race state depends only on the events received.

Whatever order events arrive in, however they are delayed or repeated, and whichever
version of a corrected event arrives first, the engine's final state (after
``flush``) equals the state from applying the unique events in canonical order.
"""

from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st

from apex.domain.events import EventEnvelope
from apex.racestate.engine import EngineConfig, RaceStateEngine, order_key
from apex.racestate.reducer import apply
from apex.racestate.state import initial_state, state_hash
from tests.unit.racestate.factory import SESSION, lap, synthetic_race

DRIVERS = ["driver_a", "driver_b", "driver_c"]

seeds = st.integers(min_value=0, max_value=10_000)
lateness = st.sampled_from([0, 1, 30, 600]).map(lambda s: timedelta(seconds=s))
snapshot_every = st.sampled_from([1, 5, 200])


def reference(events: list[EventEnvelope]) -> str:
    state = initial_state(SESSION, DRIVERS)
    for item in sorted(events, key=order_key):
        state, _ = apply(state, item)
    return state_hash(state)


def run(arrivals: list[EventEnvelope], late: timedelta, every: int) -> RaceStateEngine:
    engine = RaceStateEngine(
        initial_state(SESSION, DRIVERS), EngineConfig(lateness=late, snapshot_every=every)
    )
    for item in arrivals:
        engine.ingest(item)
    engine.flush()
    return engine


@settings(max_examples=60, deadline=None)
@given(seed=seeds, late=lateness, every=snapshot_every, data=st.data())
def test_any_arrival_order_gives_the_same_final_state(
    seed: int, late: timedelta, every: int, data: st.DataObject
) -> None:
    events = synthetic_race(seed, drivers=3, laps=5)
    arrivals = data.draw(st.permutations(events))
    engine = run(arrivals, late, every)
    assert engine.state.seq == len(events)
    assert engine.state_hash() == reference(events)


@settings(max_examples=60, deadline=None)
@given(seed=seeds, late=lateness, data=st.data())
def test_duplicates_are_harmless(seed: int, late: timedelta, data: st.DataObject) -> None:
    events = synthetic_race(seed, drivers=3, laps=5)
    repeats = data.draw(st.lists(st.sampled_from(events), max_size=25))
    arrivals = data.draw(st.permutations(events + repeats))
    engine = run(arrivals, late, 5)
    assert engine.stats["duplicates_dropped"] == len(repeats)
    assert engine.state_hash() == reference(events)


@settings(max_examples=60, deadline=None)
@given(seed=seeds, late=lateness, data=st.data())
def test_delayed_delivery_gives_the_same_final_state(
    seed: int, late: timedelta, data: st.DataObject
) -> None:
    events = synthetic_race(seed, drivers=3, laps=5)
    delays = data.draw(
        st.lists(
            st.integers(min_value=0, max_value=900), min_size=len(events), max_size=len(events)
        )
    )
    # Deliver in order of (availability + network delay): a realistic live feed.
    arrivals = [
        e
        for _, e in sorted(
            zip(delays, events, strict=True),
            key=lambda pair: (
                pair[1].available_at_utc + timedelta(seconds=pair[0]),
                order_key(pair[1]),
            ),
        )
    ]
    engine = run(arrivals, late, 5)
    assert engine.state_hash() == reference(events)


@settings(max_examples=40, deadline=None)
@given(seed=seeds, data=st.data())
def test_corrections_win_whatever_order_they_arrive_in(seed: int, data: st.DataObject) -> None:
    events = synthetic_race(seed, drivers=3, laps=5)
    laps = [e for e in events if e.event_type == "lap_completed"]
    picks = data.draw(
        st.lists(st.sampled_from(range(len(laps))), min_size=1, max_size=4, unique=True)
    )
    targets = [laps[i] for i in picks]
    corrections = [
        lap(
            str(e.driver_id),
            int(e.lap or 0),
            e.event_time_utc,
            90_001 + i,
            delay=timedelta(minutes=10),
        )
        for i, e in enumerate(targets)
    ]
    arrivals = data.draw(st.permutations(events + corrections))
    engine = run(arrivals, timedelta(seconds=30), 5)
    corrected = {c.event_id for c in corrections}
    final_events = [e for e in events if e.event_id not in corrected] + corrections
    assert engine.stats["conflicting_duplicates"] == len(corrections)
    assert engine.state_hash() == reference(final_events)


@settings(max_examples=20, deadline=None)
@given(seed=seeds, data=st.data())
def test_checkpoints_are_identical_however_events_arrive(seed: int, data: st.DataObject) -> None:
    events = synthetic_race(seed, drivers=3, laps=5)
    ordered = run(sorted(events, key=order_key), timedelta(0), 5)
    shuffled = run(data.draw(st.permutations(events)), timedelta(seconds=30), 5)
    assert shuffled.checkpoints() == ordered.checkpoints()
    assert [e.event_id for e in shuffled.history] == [e.event_id for e in ordered.history]
