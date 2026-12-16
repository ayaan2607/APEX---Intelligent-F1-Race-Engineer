"""A session followed live: messages in, race state and advice out (decision L4).

:class:`LiveSession` has no clock and no connection of its own. It is told what arrived and
when, and works in steps of one second between arrivals. The same inputs at the same times
therefore always give the same result, whether they come from OpenF1, the simulator or a
recording.

It also says what to fetch from the REST API, through :meth:`LiveSession.take_wanted`:
everything after each (re)connection and every two minutes, and the data concerned when
something is missing. Whoever runs the session fetches it and hands it in as a
:class:`~apex.ingestion.live_events.Snapshot`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from apex.features.feed import LiveFeed, RaceFeed
from apex.ingestion.live_events import (
    TOPICS,
    EventChanges,
    Hole,
    LiveTiming,
    Message,
    Snapshot,
)
from apex.streaming.live_health import (
    HealthLog,
    Link,
    LoggedProblem,
    problems,
    why_no_advice,
)
from apex.streaming.race_replay import Listener, Tick

STEP = timedelta(seconds=1)
CHECK_EVERY = timedelta(minutes=2)
"""Everything is fetched again this often: the only way to notice lost race-control messages."""
RETRY_AFTER = timedelta(seconds=30)
HOLE_WAIT = {
    "lap": timedelta(seconds=10),
    "stint": timedelta(seconds=10),
    "pit": timedelta(seconds=60),
}
"""Data gets this long to arrive before it counts as missing. A stop is published when the
car leaves the pit lane, some time after its new lap and stint have begun."""
HOLE_TRIES = 10
_TOPIC_OF = {"lap": "laps", "pit": "pit", "stint": "stints"}


@dataclass(frozen=True)
class LinkChange:
    """The connection came up or went down."""

    up: bool
    reason: str


@dataclass(frozen=True)
class FetchFailed:
    """A catch-up request got no usable answer."""

    topic: str
    reason: str


@dataclass(frozen=True)
class Wanted:
    """A catch-up request to send."""

    topic: str
    after_id: int


type Input = Message | Snapshot | LinkChange | FetchFailed


@dataclass
class _Request:
    asked: datetime
    open: bool = True


class LiveListener(Listener, Protocol):
    """Follows a live session. Its results may be ready between two seconds."""

    def poll(self, feed: RaceFeed, now: datetime) -> None:
        """Take in what has been calculated meanwhile."""


class LiveSession:
    """One session as it happens.

    Args:
        timing: Turns records into events.
        feed: Race state and lap table.
        listener: Told about every change, like the listener of a replay.
        record: Receives every input with its time, before it is used.
        on_problem: Receives feed problems as they begin and end.
        on_events: Receives every change of the events with its time.
    """

    def __init__(
        self,
        timing: LiveTiming,
        feed: LiveFeed,
        listener: LiveListener | None = None,
        record: Callable[[datetime, Input], None] | None = None,
        on_problem: Callable[[LoggedProblem], None] | None = None,
        on_events: Callable[[EventChanges, datetime], None] | None = None,
    ) -> None:
        """Start before anything has arrived."""
        self.timing, self.feed = timing, feed
        self.link = Link()
        self.health = HealthLog()
        self.stats: Counter[str] = Counter()
        self.now: datetime | None = None
        self.last_message: datetime | None = None
        self._listener, self._record = listener, record
        self._on_problem, self._on_events = on_problem, on_events
        self._requests: dict[str, _Request] = {}
        self._wanted: list[Wanted] = []
        self._asked: list[datetime] = []
        self._holes: dict[Hole, datetime] = {}
        self._tries: Counter[str] = Counter()
        self._to_catch_up: set[str] = set(TOPICS)

    # Input -----------------------------------------------------------------------

    def advance(self, now: datetime) -> None:
        """Let time pass until ``now``, one whole second after the other."""
        if self.now is None:
            self.now = now.replace(microsecond=0)
            self._second()
        while self.now + STEP <= now:
            self.now += STEP
            self._second()

    def receive(self, item: Input, now: datetime) -> None:
        """Take in what arrived at ``now``."""
        self.advance(now)
        if self._record is not None:
            self._record(now, item)
        if isinstance(item, LinkChange):
            self._link(item, now)
        elif isinstance(item, FetchFailed):
            self.stats["failed_requests"] += 1
            if item.topic in self._requests:
                self._requests[item.topic].open = False
        elif isinstance(item, Message):
            self.stats["messages"] += 1
            self.last_message = now
            self._apply(self.timing.message(item, now), now)
        else:
            self.stats["snapshots"] += 1
            request = self._requests.get(item.topic)
            if request is not None:
                request.open = False
            self._apply(self.timing.snapshot(item, now), now)
            self._check_caught_up(item.topic)

    def poll(self, now: datetime) -> None:
        """Let the listener take in what it has calculated meanwhile."""
        if self._listener is not None and self.now is not None:
            self._listener.poll(self.feed, max(now, self.now))

    def ask_again(self) -> None:
        """Ask for everything once more, e.g. at the end of the session."""
        assert self.now is not None
        for topic in TOPICS:
            self._ask(topic, self.now)

    def take_wanted(self) -> list[Wanted]:
        """The requests to send now."""
        wanted, self._wanted = self._wanted, []
        return wanted

    # Queries ---------------------------------------------------------------------

    def why_no_advice(self, drivers: tuple[str, ...]) -> str | None:
        """Why the feed is not good enough to advise these cars (``None``: it is)."""
        return why_no_advice(self.health.current, drivers, self.feed.state)

    @property
    def busiest_minute(self) -> int:
        """The most requests asked for within one minute."""
        minute = timedelta(minutes=1)
        return max(
            (sum(t <= other < t + minute for other in self._asked) for t in self._asked),
            default=0,
        )

    # Inside ------------------------------------------------------------------------

    def _link(self, change: LinkChange, now: datetime) -> None:
        was_up = self.link.up
        self.link = Link(change.up, False, change.reason, now)
        if not change.up:
            self.stats["connection_losses"] += was_up
            return
        self.stats["connections"] += 1
        self._to_catch_up = set(TOPICS)
        for topic in TOPICS:
            self._ask(topic, now)

    def _ask(self, topic: str, now: datetime) -> None:
        self._requests[topic] = _Request(now)
        self._wanted.append(Wanted(topic, self.timing.last_id))
        self._asked.append(now)
        self.stats["requests"] += 1

    def _check_caught_up(self, topic: str) -> None:
        if self.link.up and not self.link.caught_up:
            self._to_catch_up.discard(topic)
            self.link.caught_up = not self._to_catch_up

    def _apply(self, changes: EventChanges, now: datetime) -> None:
        self._holes = {h: self._holes.get(h, now) for h in self.timing.holes()}
        if not changes:
            return
        self.stats["events_changed"] += len(changes.changed)
        self.stats["events_withdrawn"] += len(changes.withdrawn)
        self.feed.revise(changes.changed, changes.withdrawn)
        if self._on_events is not None:
            self._on_events(changes, now)
        if self._listener is not None:
            self._listener.after(self.feed, Tick(now, tuple(changes.changed)))

    def _second(self) -> None:
        now = self.now
        assert now is not None
        missing = [h for h, since in self._holes.items() if now - since >= HOLE_WAIT[h.kind]]
        found = problems(
            self.feed.state,
            self.link,
            missing,
            self.last_message,
            self.health.silent_cars,
            now,
        )
        for entry in self.health.update(found, now):
            if self._on_problem is not None:
                self._on_problem(entry)
        if self._listener is not None:
            self._listener.before(self.feed, now, False)
        if self.link.up:
            self._fetch_what_is_missing({_TOPIC_OF[h.kind] for h in missing}, now)

    def _fetch_what_is_missing(self, incomplete: set[str], now: datetime) -> None:
        for topic in TOPICS:
            request = self._requests.get(topic)
            if request is None:
                continue
            waited = now - request.asked
            if topic not in incomplete:
                self._tries[topic] = 0
            failed = topic in self._to_catch_up and not request.open
            if waited >= CHECK_EVERY or (failed and waited >= RETRY_AFTER):
                self._ask(topic, now)
            elif topic in incomplete and self._tries[topic] < HOLE_TRIES and waited >= RETRY_AFTER:
                self._tries[topic] += 1
                self._ask(topic, now)


__all__ = ["FetchFailed", "Input", "LinkChange", "LiveSession", "Wanted"]
