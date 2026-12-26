"""Where advice is calculated (decision V1).

Each worker takes one calculation at a time and hands the result back when asked. They differ
only in when that is, so replay, simulation and live mode share everything else:

* :class:`AtOnce` calculates on the spot: a replay, where race time stands still meanwhile.
* :class:`InRaceTime` calculates on the spot too, but hands the result over only after the
  calculation would have ended: as many seconds of race time as it took, or a fixed number,
  which makes the whole run repeatable.
* :class:`Beside` calculates in a thread of its own while the race goes on.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Event
from typing import Any, Protocol

from apex.recommendation.record import Dropped, Recommendation

type Job = Callable[[Callable[[], None]], Recommendation]
"""A calculation. It gets a function to call now and then, which raises
:class:`~apex.recommendation.record.Dropped` once the result is no longer wanted."""


@dataclass(frozen=True)
class Done:
    """A finished calculation and how many seconds it took."""

    record: Recommendation
    took_s: float


class Worker(Protocol):
    """Calculates one thing at a time."""

    def submit(self, job: Job, now: datetime) -> None:
        """Start a calculation at race time ``now``."""

    def poll(self, now: datetime) -> Done | None:
        """The result, once there is one."""

    def drop(self) -> None:
        """Give up the calculation under way."""

    def close(self) -> None:
        """Give up and stop for good."""


class InRaceTime:
    """Calculates on the spot and delivers later in race time.

    Args:
        delay: Race time every calculation takes (``None``: what it really took).
        unwanted: Asked during a calculation: whether it can be given up.
    """

    def __init__(
        self, delay: timedelta | None = None, unwanted: Callable[[], bool] = lambda: False
    ) -> None:
        """Start idle."""
        self._delay, self._unwanted = delay, unwanted
        self._waiting: tuple[datetime, Done] | None = None

    def check(self) -> None:
        """Give up if nobody wants the result any more.

        Raises:
            Dropped: when that is so.
        """
        if self._unwanted():
            raise Dropped

    def submit(self, job: Job, now: datetime) -> None:
        """Calculate now; a calculation given up has no result."""
        self._waiting = None
        started = time.perf_counter()
        try:
            record = job(self.check)
        except Dropped:
            return
        took = time.perf_counter() - started
        delay = timedelta(seconds=took) if self._delay is None else self._delay
        self._waiting = (now + delay, Done(record, took))

    def poll(self, now: datetime) -> Done | None:
        """The result once its time has come."""
        if self._waiting is None or now < self._waiting[0]:
            return None
        _, done = self._waiting
        self._waiting = None
        return done

    def drop(self) -> None:
        """Forget the result."""
        self._waiting = None

    def close(self) -> None:
        """Forget the result."""
        self.drop()


class AtOnce(InRaceTime):
    """Calculates on the spot; the result is there at once."""

    def __init__(self, unwanted: Callable[[], bool] = lambda: False) -> None:
        """Start idle."""
        super().__init__(timedelta(0), unwanted)


class Beside:
    """Calculates in a thread of its own."""

    def __init__(self) -> None:
        """Start idle."""
        self._pool = ThreadPoolExecutor(1, "advice")
        self._running: Future[Done] | None = None
        self._unwanted = Event()

    def submit(self, job: Job, now: datetime) -> None:
        """Start calculating; what was dropped before is left first."""
        unwanted = self._unwanted = Event()

        def check() -> None:
            if unwanted.is_set():
                raise Dropped

        def run() -> Done:
            check()
            started = time.perf_counter()
            return Done(job(check), time.perf_counter() - started)

        self._running = self._pool.submit(run)

    def poll(self, now: datetime) -> Done | None:
        """The result, if the calculation has ended."""
        if self._running is None or not self._running.done():
            return None
        running, self._running = self._running, None
        return running.result()

    def drop(self) -> None:
        """Tell the calculation to stop at the next opportunity."""
        self._unwanted.set()
        self._running = None

    def close(self) -> None:
        """Stop, and wait until the thread has ended."""
        self.drop()
        self._pool.shutdown()


def worker_for(speed: Any, delay_s: float) -> Worker:
    """For a simulated race: in real time if it is paced, else with a fixed delay."""
    return InRaceTime(timedelta(seconds=delay_s)) if speed is None else Beside()


__all__ = ["AtOnce", "Beside", "Done", "InRaceTime", "Job", "Worker", "worker_for"]
