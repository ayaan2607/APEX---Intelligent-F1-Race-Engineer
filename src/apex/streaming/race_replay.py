"""Plays a stored race back as if it were happening (decision R5).

:class:`RaceReplay` feeds stored events to a :class:`~apex.features.feed.RaceFeed` in the
order they became available, at a chosen speed. It can be paused, resumed, sped up or
slowed down, and moved to another lap. Going back rebuilds the race from its start.

Playback changes only when events are delivered, never which events are known at a given
race time, so what is computed from the feed does not depend on it. A replay is always
labelled ``replay``: it is delayed historical data, not live data.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import groupby
from typing import Protocol

from apex.domain.enums import EventMode, SessionPhase
from apex.domain.events import EventEnvelope
from apex.domain.events.payloads import RaceControlMessage, SessionStatusChanged
from apex.domain.events.types import EventType
from apex.features.feed import RaceFeed
from apex.features.laps import SessionContext, availability_order, pit_source_of
from apex.racestate.derive import session_phase_after

SLICE_S = 0.2
"""While waiting, controls are looked at this often (seconds)."""
_LAP = EventType.LAP_COMPLETED


class ReplayStatus(StrEnum):
    """Where playback stands."""

    READY = "ready"
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPED = "stopped"
    FINISHED = "finished"


def _starts_session(event: EventEnvelope) -> bool:
    payload = event.payload
    if isinstance(payload, RaceControlMessage):
        phase = session_phase_after(category=payload.category, message=payload.message)
        return phase is SessionPhase.STARTED
    return isinstance(payload, SessionStatusChanged) and payload.status is SessionPhase.STARTED


@dataclass(frozen=True)
class Tick:
    """Everything that became known at one moment of the race.

    Attributes:
        skipping: The replay is moving to another lap: nothing is to be computed.
    """

    moment: datetime
    events: tuple[EventEnvelope, ...]
    skipping: bool = False


class Listener(Protocol):
    """Follows a replay."""

    def restart(self) -> None:
        """The replay goes back to the start of the race."""

    def before(self, feed: RaceFeed, moment: datetime, skipping: bool) -> None:
        """Race time is about to reach ``moment``; its events are not applied yet."""

    def after(self, feed: RaceFeed, tick: Tick) -> None:
        """The events of ``tick`` have been applied."""


class RaceReplay:
    """Playback of one stored race.

    Args:
        events: The session's stored events, in any order.
        context: Static session facts.
        entry_list: Entered drivers.
        listener: Called around every step.
        now_s: Monotonic clock in seconds.
        sleep: Waits for a number of seconds.
    """

    mode = EventMode.REPLAY

    def __init__(
        self,
        events: Sequence[EventEnvelope],
        context: SessionContext,
        entry_list: Sequence[str],
        listener: Listener | None = None,
        *,
        now_s: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Prepare the race at its start."""
        self._context, self._entries = context, list(entry_list)
        self._pit_source = pit_source_of(events)
        self._steps = [
            (moment, tuple(batch))
            for moment, batch in groupby(
                availability_order(events), key=lambda e: e.available_at_utc
            )
        ]
        self._listener = listener
        self._now_s, self._sleep = now_s, sleep
        self._next = 0
        self.feed = self._new_feed()
        self.status = ReplayStatus.READY if self._steps else ReplayStatus.FINISHED
        self.speed: float | None = None
        self._anchor: tuple[float, datetime] | None = None
        self._held: datetime | None = None  # where the clock was when it was last stopped
        self._lights_out = self._find_lights_out()
        self.last_lap = max((e.lap or 0 for e in events if e.event_type is _LAP), default=0)

    def _find_lights_out(self) -> int:
        """The step after the race starts: the last ``SESSION STARTED`` before anybody races.

        What is stored before it, an hour or more, is the wait on the grid. Without that
        message the first tyres count, and without those the first message.
        """
        found = tyres = 0
        for i, (_, batch) in enumerate(self._steps):
            kinds = {e.event_type for e in batch}
            if _LAP in kinds or (found and EventType.PIT_ENTRY in kinds):
                break
            if any(_starts_session(e) for e in batch):
                found = i + 1
            if not tyres and EventType.STINT_STARTED in kinds:
                tyres = i + 1
        return found or tyres

    # State -----------------------------------------------------------------

    @property
    def now(self) -> datetime | None:
        """Race time reached (``None`` before the first event)."""
        return self.feed.now

    @property
    def clock(self) -> datetime | None:
        """Race time now: it also runs between two messages, up to the next one."""
        now: datetime | None = self.now
        if now is None or self.speed is None or self._anchor is None:
            return self._held or now
        if self.status is not ReplayStatus.PLAYING or self._next >= len(self._steps):
            return self._held or now
        started, race = self._anchor
        reached = race + timedelta(seconds=(self._now_s() - started) * self.speed)
        due: datetime = self._steps[self._next][0]
        return max(now, min(reached, due))

    @property
    def lap(self) -> int:
        """Laps completed by the leader."""
        return self.feed.state.leader_laps

    # Controls (may be called from the listener or from ``control``) -----------

    def pause(self) -> None:
        """Hold the race where it is."""
        if self.status is ReplayStatus.PLAYING:
            self._held = self.clock
            self.status = ReplayStatus.PAUSED

    def resume(self) -> None:
        """Carry on after a pause."""
        if self.status is ReplayStatus.PAUSED:
            self.status, self._anchor = ReplayStatus.PLAYING, None

    def stop(self) -> None:
        """End playback; :meth:`play` can carry on from here later."""
        if self.status in (ReplayStatus.PLAYING, ReplayStatus.PAUSED):
            self.status = ReplayStatus.STOPPED

    def set_speed(self, speed: float | None) -> None:
        """Race seconds per second; ``None`` plays as fast as possible.

        Raises:
            ValueError: unless the speed is positive.
        """
        if speed is not None and speed <= 0:
            raise ValueError("the playback speed must be positive")
        self._held = self.clock
        self.speed, self._anchor = speed, None

    def step_after(self, lap: int) -> int:
        """The step that follows the leader's completion of ``lap`` (0 = lights out).

        Raises:
            ValueError: when the race has no such lap.
        """
        if lap < 0:
            raise ValueError("laps start at 0")
        if lap == 0:
            return self._lights_out
        for i, (_, batch) in enumerate(self._steps):
            if any(e.event_type is _LAP and e.lap is not None and e.lap >= lap for e in batch):
                return i + 1
        raise ValueError(f"the race has no lap {lap}")

    def seek_lap(self, lap: int) -> None:
        """Go to the moment the leader completes ``lap`` (0 = lights out).

        Raises:
            ValueError: when the race has no such lap.
        """
        target = self.step_after(lap)
        if target < self._next:
            self._next, self.feed = 0, self._new_feed()
            if self._listener is not None:
                self._listener.restart()
        while self._next < target:
            self._step(skipping=True)
        self._anchor = self._held = None
        if self.status is ReplayStatus.FINISHED and self._next < len(self._steps):
            self.status = ReplayStatus.READY

    # Playback ----------------------------------------------------------------

    def play(
        self, speed: float | None = None, control: Callable[[RaceReplay], None] | None = None
    ) -> ReplayStatus:
        """Play until the end of the race or :meth:`stop`.

        Args:
            speed: Race seconds per second; ``None`` plays as fast as possible.
            control: Called between steps and while waiting; may use the controls.
        """
        self.set_speed(speed)
        if self.status is ReplayStatus.FINISHED:
            return self.status
        self.status = ReplayStatus.PLAYING
        while True:
            if control is not None:
                control(self)
            if self.status is ReplayStatus.STOPPED:
                return self.status
            if self.status is ReplayStatus.PAUSED:
                if control is None:  # nobody could resume it
                    return self.status
                self._sleep(SLICE_S)
                continue
            if self._next >= len(self._steps):
                self.status = ReplayStatus.FINISHED
                return self.status
            wait = self._wait_s(self._steps[self._next][0])
            if wait > 0:
                self._sleep(min(wait, SLICE_S))
                continue
            self._step(skipping=False)

    def _wait_s(self, moment: datetime) -> float:
        """Seconds until ``moment`` is due."""
        if self.speed is None:
            return 0.0
        if self._anchor is None:
            self._anchor = (self._now_s(), self._held or self.now or moment)
        started, race = self._anchor
        return started + (moment - race).total_seconds() / self.speed - self._now_s()

    def _step(self, *, skipping: bool) -> None:
        moment, batch = self._steps[self._next]
        self._held = None
        if self._listener is not None:
            self._listener.before(self.feed, moment, skipping)
        self.feed.apply(batch, moment)
        self._next += 1
        if self._listener is not None:
            self._listener.after(self.feed, Tick(moment, batch, skipping))

    def _new_feed(self) -> RaceFeed:
        return RaceFeed(self._context, self._entries, self._pit_source)


__all__ = ["Listener", "RaceReplay", "ReplayStatus", "Tick"]
