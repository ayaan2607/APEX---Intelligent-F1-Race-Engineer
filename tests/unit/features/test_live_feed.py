"""A live feed holds what a replay of the same events holds, however they arrived."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from itertools import groupby
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apex.domain.events import EventEnvelope
from apex.domain.events.types import EventType
from apex.features.feed import LiveFeed, RaceFeed
from apex.features.laps import SessionContext, availability_order, pit_source_of
from tests.fakes.openf1_race import CARS, race_records
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS, feed_until
from tests.unit.ingestion.test_live_events import everything
from tests.unit.racestate.factory import synthetic_race

EVENTS = synthetic_race(seed=2, laps=LAPS)


def assert_same(live: RaceFeed, events: list[EventEnvelope]) -> None:
    truth = feed_until(events)
    assert live.engine.state_hash() == truth.engine.state_hash()
    assert live.table().equals(truth.table())


@settings(max_examples=10, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(order=st.randoms(use_true_random=False), size=st.integers(1, 12))
def test_any_order_and_batching_gives_the_replay(order: Any, size: int) -> None:
    events = list(EVENTS)
    order.shuffle(events)
    feed = LiveFeed(CONTEXT, DRIVERS)
    for start in range(0, len(events), size):
        feed.revise(events[start : start + size])
    assert_same(feed, EVENTS)


def test_the_picture_is_right_at_every_moment_of_a_disordered_race() -> None:
    feed = LiveFeed(CONTEXT, DRIVERS)
    known: list[EventEnvelope] = []
    # Swap neighbours: every second event arrives before the one it follows.
    events = sorted(EVENTS, key=lambda e: (e.available_at_utc, str(e.event_id)))
    for k in range(0, len(events) - 1, 2):
        for event in (events[k + 1], events[k]):
            feed.revise([event])
            known.append(event)
        if k % 20 == 0 and any(e.event_type is EventType.PIT_EXIT for e in known):
            assert_same(feed, known)


def test_a_corrected_and_a_withdrawn_event_leave_no_trace() -> None:
    feed = LiveFeed(CONTEXT, DRIVERS)
    laps = [e for e in EVENTS if e.event_type is EventType.LAP_COMPLETED]
    target = laps[len(laps) // 2]
    wrong = target.model_copy(
        update={"event_time_utc": target.event_time_utc - timedelta(seconds=7)}
    )
    feed.revise([wrong if e is target else e for e in EVENTS])
    feed.revise([target])
    assert_same(feed, EVENTS)
    feed.revise([], [target.event_id])
    assert_same(feed, [e for e in EVENTS if e is not target])


def test_only_the_laps_since_the_change_are_worked_out_again() -> None:
    feed = LiveFeed(CONTEXT, DRIVERS)
    last = max(EVENTS, key=lambda e: e.available_at_utc)
    feed.revise(e for e in EVENTS if e is not last)
    before = feed.reapplied
    feed.revise([last])
    assert feed.reapplied - before < len(EVENTS) / 4


def test_stops_are_inferred_when_no_pit_record_ever_arrives() -> None:
    records = {t: rows for t, rows in race_records().items() if t != "pit"}
    events = everything(records).events
    context = SessionContext(
        "2024-01-R", 2024, "bahrain", "R", {d: "team_x" for d in CARS.values()}
    )
    feed = LiveFeed(context, sorted(CARS.values()))
    for event in events:
        feed.revise([event])
    assert feed.builder.inferred
    truth = RaceFeed(context, sorted(CARS.values()), pit_source_of(events))
    for moment, batch in groupby(availability_order(events), key=lambda e: e.available_at_utc):
        truth.apply(batch, moment)
    assert feed.table().equals(truth.table())


def test_nothing_changes_without_news() -> None:
    feed = LiveFeed(replace(CONTEXT), DRIVERS)
    feed.revise([])
    assert feed.now is None
