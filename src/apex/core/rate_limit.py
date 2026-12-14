"""Client-side rate limiting.

A :class:`RateLimiter` enforces several sliding-window limits at once (for example
4 requests per second *and* 500 per hour). Time comes from an injected clock and
waiting goes through an injected ``sleep``, so tests run instantly and exactly.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from apex.core.clock import Clock

Sleep = Callable[[float], None]
"""Blocks for the given number of seconds."""


def system_sleep(seconds: float) -> None:
    """Sleep using the operating system clock."""
    time.sleep(seconds)


@dataclass(frozen=True)
class RateLimit:
    """At most ``max_requests`` within any window of length ``period``."""

    max_requests: int
    period: timedelta

    def __post_init__(self) -> None:
        """Validate the limit."""
        if self.max_requests < 1:
            raise ValueError("max_requests must be at least 1")
        if self.period <= timedelta(0):
            raise ValueError("period must be positive")


class RateLimiter:
    """Sliding-window limiter over one or more :class:`RateLimit` s.

    Args:
        limits: Limits that must all hold.
        clock: Source of the current time.
        sleep: Called to wait; must advance ``clock`` by the same amount.
    """

    def __init__(self, limits: Sequence[RateLimit], clock: Clock, sleep: Sleep) -> None:
        """Create a limiter with no recorded requests."""
        if not limits:
            raise ValueError("at least one limit is required")
        self._limits = tuple(limits)
        self._clock = clock
        self._sleep = sleep
        longest = max(limit.max_requests for limit in self._limits)
        self._history: deque[datetime] = deque(maxlen=longest)

    def _wait_needed(self, now: datetime) -> timedelta:
        wait = timedelta(0)
        for limit in self._limits:
            if len(self._history) < limit.max_requests:
                continue
            # The request that would leave the window when this one is admitted.
            oldest_in_window = self._history[-limit.max_requests]
            free_at = oldest_in_window + limit.period
            wait = max(wait, free_at - now)
        return wait

    def acquire(self) -> None:
        """Block until a request is allowed, then record it."""
        while True:
            now = self._clock.now()
            wait = self._wait_needed(now)
            if wait <= timedelta(0):
                self._history.append(now)
                return
            self._sleep(wait.total_seconds())

    def wait(self, seconds: float) -> None:
        """Pause for ``seconds`` (e.g. a server's ``Retry-After``)."""
        if seconds > 0:
            self._sleep(seconds)
