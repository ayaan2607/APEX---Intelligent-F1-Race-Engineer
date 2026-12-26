"""Whoever watches a replay is in control of it."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apex.domain.events.types import EventType
from apex.recommendation.record import Dropped
from apex.streaming.race_replay import RaceReplay, ReplayStatus
from apex.streaming.workers import AtOnce
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS
from tests.unit.racestate.factory import T0, race_control
from tests.unit.streaming.test_race_replay import EVENTS, make

NOW = datetime(2024, 7, 7, 14, tzinfo=UTC)


def test_lap_zero_is_lights_out_not_an_hour_before() -> None:
    lights_out = min(e.available_at_utc for e in EVENTS if e.event_type is EventType.STINT_STARTED)
    replay = RaceReplay(EVENTS, CONTEXT, DRIVERS)
    replay.seek_lap(0)
    assert (replay.now, replay.lap) == (lights_out, 0)
    replay.seek_lap(3)
    replay.seek_lap(0)
    assert (replay.now, replay.lap) == (lights_out, 0)
    assert replay.last_lap == LAPS


def test_an_aborted_start_is_not_lights_out() -> None:
    early = T0 - timedelta(hours=1)
    events = [*EVENTS, race_control(early, "SESSION STARTED", category="SessionStatus")]
    replay = RaceReplay(events, CONTEXT, DRIVERS)
    replay.seek_lap(0)
    assert replay.now is not None
    assert replay.now >= T0


def test_without_a_start_in_the_data_the_tyres_count_then_the_first_message() -> None:
    silent = [e for e in EVENTS if e.event_type is not EventType.RACE_CONTROL_MESSAGE]
    replay = RaceReplay(silent, CONTEXT, DRIVERS)
    replay.seek_lap(0)
    assert replay.now is not None
    assert replay.lap == 0
    bare = [e for e in silent if e.event_type is not EventType.STINT_STARTED]
    replay = RaceReplay(bare, CONTEXT, DRIVERS)
    replay.seek_lap(0)
    assert replay.now is None


def test_the_clock_runs_between_two_messages_but_never_past_the_next() -> None:
    replay, _, time = make()
    replay.seek_lap(1)
    start = replay.now
    assert start is not None
    assert replay.clock == start
    seen: list[float] = []

    def look(current: RaceReplay) -> None:
        assert current.clock is not None
        assert current.now is not None
        assert current.clock >= current.now
        seen.append((current.clock - start).total_seconds() - time.now)
        if len(seen) == 20:
            current.stop()

    replay.play(1.0, look)
    assert max(abs(s) for s in seen) < 0.5


@pytest.mark.parametrize("hurried", [True, False])
def test_a_calculation_nobody_wants_any_more_is_given_up(hurried: bool) -> None:
    worker = AtOnce(lambda: hurried)

    def job(check: Callable[[], None]) -> Any:
        check()
        return "advice"

    worker.submit(job, NOW)
    done = worker.poll(NOW)
    assert (done is None) is hurried
    with pytest.raises(Dropped):
        AtOnce(lambda: True).check()


def test_a_call_follows_a_jump_even_while_paused() -> None:
    replay, out, _ = make()
    replay.seek_lap(5)
    listener: Any = replay._listener
    assert not out
    assert replay.now is not None
    listener.ask_now(replay.feed, replay.now)
    assert [a.lap for a in out] == [listener.subjects[0].watcher.lap]
    assert listener.overview is not None
    assert not listener.calculating
    assert replay.status is ReplayStatus.READY


def test_nothing_is_asked_before_our_first_lap() -> None:
    replay, out, _ = make()
    replay.seek_lap(0)
    listener: Any = replay._listener
    assert replay.now is not None
    listener.ask_now(replay.feed, replay.now)
    assert not out


def test_pausing_and_changing_speed_do_not_turn_the_clock_back() -> None:
    replay, _, time = make()
    replay.seek_lap(1)
    seen: list[datetime] = []
    turns = 0

    def turn(current: RaceReplay) -> None:
        nonlocal turns
        turns += 1
        assert current.clock is not None
        seen.append(current.clock)
        if current.status is ReplayStatus.PAUSED:
            current.resume()
        elif turns % 7 == 0:
            current.pause()
        elif turns % 5 == 0:
            current.set_speed(2.0 if current.speed == 1.0 else 1.0)
        if turns == 60:
            current.stop()

    replay.play(1.0, turn)
    assert seen == sorted(seen)
    assert (seen[-1] - seen[0]).total_seconds() >= time.now * 0.9
