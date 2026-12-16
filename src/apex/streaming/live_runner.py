"""Follows a session in real time: connection, catch-up requests and storage (decision L4).

Messages arrive in the connection's thread and wait in a queue with their time of receipt.
One thread applies them. Advice is calculated elsewhere (:mod:`apex.streaming.workers`) and
its result is looked for after every message, at least five times a second. Catch-up requests
run in a thread of their own and their answers join the same queue.

:attr:`LiveRunner.behind_s` holds how long the slowest message waited until it was applied.
"""

from __future__ import annotations

import queue
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Protocol

from apex.core.clock import Clock
from apex.domain.enums import SessionPhase
from apex.ingestion.live_events import Message, Snapshot
from apex.streaming.live_session import FetchFailed, Input, LinkChange, LiveSession, Wanted

WAIT_S = 0.2
OVER = (SessionPhase.FINISHED, SessionPhase.FINALISED, SessionPhase.ENDS)
AFTER_FINISH = timedelta(minutes=10)
"""Results come a few minutes after the end."""

Fetch = Callable[[str], Sequence[Mapping[str, Any]]]


class Feed(Protocol):
    """A connection that delivers messages until it is stopped."""

    def start(self) -> None:
        """Connect in the background."""

    def stop(self) -> None:
        """Disconnect."""


class LiveRunner:
    """Runs a :class:`LiveSession` in real time.

    Args:
        session: The session.
        fetch: Returns every record of one topic from the REST API.
        clock: Clock.
        every_second: Called about once a second, e.g. to store what is new.
    """

    def __init__(
        self,
        session: LiveSession,
        fetch: Fetch,
        clock: Clock,
        every_second: Callable[[], None] | None = None,
    ) -> None:
        """Prepare; :meth:`run` starts."""
        self.session = session
        self._fetch, self._clock, self._every_second = fetch, clock, every_second
        self._inbox: queue.SimpleQueue[tuple[datetime, Input]] = queue.SimpleQueue()
        self._stopping = False
        self.behind_s = 0.0

    # Called from other threads ---------------------------------------------------

    def on_record(self, topic: str, record: dict[str, Any], received: datetime) -> None:
        """A message arrived."""
        self._inbox.put((received, Message(topic, record)))

    def on_link(self, up: bool, reason: str, at: datetime) -> None:
        """The connection came up or went down."""
        self._inbox.put((at, LinkChange(up, reason)))

    def stop(self) -> None:
        """End :meth:`run` soon."""
        self._stopping = True

    def _ask(self, wanted: Wanted) -> None:
        answer: Input
        try:
            answer = Snapshot(wanted.topic, tuple(self._fetch(wanted.topic)), wanted.after_id)
        except Exception as error:  # a failed request must never end a live session
            answer = FetchFailed(wanted.topic, type(error).__name__)
        self._inbox.put((self._clock.now(), answer))

    # The session's own thread ------------------------------------------------------

    def run(self, feed: Feed, until: datetime | None = None) -> None:
        """Follow the session until it is over, ``until``, or :meth:`stop`."""
        last_second: datetime | None = None
        feed.start()
        try:
            with ThreadPoolExecutor(1) as requests:
                while not self._stopping:
                    self._next()
                    self.session.poll(self._clock.now())
                    for wanted in self.session.take_wanted():
                        requests.submit(self._ask, wanted)
                    if self._every_second is not None and self.session.now != last_second:
                        last_second = self.session.now
                        self._every_second()
                    now = self._clock.now()
                    if (until is not None and now >= until) or self._over(now):
                        break
        finally:
            feed.stop()
            if self._every_second is not None:
                self._every_second()

    def _next(self) -> None:
        try:
            at, item = self._inbox.get(timeout=WAIT_S)
        except queue.Empty:
            self.session.advance(self._clock.now())
            return
        # Time never goes back, even if the clock was read before the message was taken out.
        now = self.session.now
        self.session.receive(item, at if now is None else max(at, now))
        self.behind_s = max(self.behind_s, (self._clock.now() - at).total_seconds())

    def _over(self, now: datetime) -> bool:
        phase = self.session.feed.state.session_phase
        if getattr(phase, "value", None) not in OVER:
            return False
        ended: datetime = phase.as_of_utc  # type: ignore[union-attr]
        return now >= ended + AFTER_FINISH


__all__ = ["AFTER_FINISH", "Feed", "LiveRunner"]
