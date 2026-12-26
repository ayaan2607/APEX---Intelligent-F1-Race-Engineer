"""Playback control, and advice that does not depend on it."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import pytest

from apex.cli.replay_commands import handle
from apex.domain.enums import EventMode
from apex.features.feed import RaceFeed
from apex.recommendation.triggers import LAP
from apex.streaming.advised_replay import AdviceListener, Subject
from apex.streaming.advised_run import ReplayRun, RunRequest
from apex.streaming.race_replay import RaceReplay, ReplayStatus
from tests.fakes.advice import FakeAdviser
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS
from tests.unit.racestate.factory import synthetic_race

EVENTS = synthetic_race(seed=1, laps=LAPS)
DURATION = (
    max(e.available_at_utc for e in EVENTS) - min(e.available_at_utc for e in EVENTS)
).total_seconds()


@dataclass
class Time:
    """A clock that moves only while the replay sleeps."""

    now: float = 0.0

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def make(
    laps: tuple[int, int] | None = None, subject: Subject | None = None
) -> tuple[RaceReplay, list[Any], Time]:
    out: list[Any] = []
    time = Time()
    adviser: Any = FakeAdviser(LAPS)
    listener = AdviceListener(adviser, [subject or Subject(("driver_b",))], out.append, laps)
    replay = RaceReplay(
        EVENTS, CONTEXT, DRIVERS, listener, now_s=lambda: time.now, sleep=time.sleep
    )
    return replay, out, time


def plain() -> list[Any]:
    replay, out, _ = make()
    assert replay.play() is ReplayStatus.FINISHED
    return out


def test_advice_comes_every_lap_and_between_laps_and_uses_only_the_past() -> None:
    out = plain()
    laps = [a for a in out if LAP in a.triggers]
    assert len(laps) == LAPS - 2
    assert any(LAP not in a.triggers for a in out)
    assert [a.moment_utc for a in out] == sorted(a.moment_utc for a in out)
    for found in out[::3]:
        short = [e for e in EVENTS if e.available_at_utc <= found.moment_utc]
        replay, again, _ = make()
        alone = RaceReplay(short, CONTEXT, DRIVERS)
        alone.play()
        assert alone.feed.engine.state_hash() == found.state_hash
        assert str(alone.feed.table().height) == found.inputs_sha256
        assert replay is not None
        assert again == []


def test_a_replay_is_never_live() -> None:
    assert make()[0].mode is EventMode.REPLAY


def test_speed_sets_the_time_it_takes_and_nothing_else() -> None:
    replay, out, time = make()
    replay.play(speed=10.0)
    assert time.now == pytest.approx(DURATION / 10, abs=0.5)
    assert out == plain()
    with pytest.raises(ValueError, match="positive"):
        replay.set_speed(0)


def test_pausing_holds_the_race_and_changes_nothing() -> None:
    replay, out, time = make()
    held: list[datetime | None] = []

    def control(current: RaceReplay) -> None:
        if current.lap == 4 and not held:
            current.pause()
            held.append(current.now)
        elif current.status is ReplayStatus.PAUSED:
            held.append(current.now)
            if len(held) > 50:
                current.resume()

    replay.play(speed=20.0, control=control)
    assert len(set(held)) == 1
    assert time.now > DURATION / 20 + 5
    assert out == plain()


def test_a_pause_nobody_can_end_returns() -> None:
    replay, _, _ = make()

    class Stopper(AdviceListener):
        def after(self, feed: RaceFeed, tick: Any) -> None:
            if feed.state.leader_laps == 3:
                replay.pause()

    replay._listener = Stopper(FakeAdviser(), [], print)  # type: ignore[arg-type]
    assert replay.play() is ReplayStatus.PAUSED
    assert replay.lap == 3


def test_jumping_gives_the_same_advice_as_playing_through() -> None:
    replay, out, _ = make()
    replay.seek_lap(6)
    assert replay.lap == 6
    assert out == []
    replay.play()
    start = out[0].moment_utc
    assert out == [a for a in plain() if a.moment_utc >= start]

    again, seen, _ = make()
    again.play()
    again.seek_lap(0)
    assert again.status is ReplayStatus.READY
    assert again.lap == 0
    assert again.now is not None  # lights out, not the first message
    again.play()
    assert seen == plain() * 2
    with pytest.raises(ValueError, match="no lap 99"):
        again.seek_lap(99)


def test_only_the_laps_asked_for_are_advised() -> None:
    replay, out, _ = make(laps=(4, 6))
    replay.play()
    assert len([a for a in out if LAP in a.triggers]) == 3


def test_a_team_gets_one_answer_per_lap() -> None:
    replay, out, _ = make(subject=Subject(("driver_a", "driver_c"), "team_x"))
    replay.play()
    assert len([a for a in out if LAP in a.triggers]) == LAPS - 2
    assert {a.drivers[0] for a in out} <= {"driver_a", "driver_c"}
    with pytest.raises(ValueError, match="a team is two"):
        Subject(("driver_a",), "team_x")


def test_typed_commands() -> None:
    replay, _, _ = make()
    asked: list[str] = []
    run = ReplayRun.__new__(ReplayRun)
    run.replay, run.listener, run.ghosts = replay, None, None
    run.request = RunRequest("2024-01", store=False)
    run.what_if = asked.append  # type: ignore[method-assign,assignment]
    assert "speed 5x" in handle("speed 5", run)
    assert "speed max" in handle("SPEED max\n", run)
    assert "lap 3" in handle("lap 3", run)
    assert "no lap 80" in handle("lap 80", run)
    assert "could not convert" in handle("speed fast", run)
    handle("what-if 25:hard", run)
    assert asked == ["25:hard"]
    assert "commands:" in handle("dance", run)
    assert handle("pause", run).startswith("[replay]")
