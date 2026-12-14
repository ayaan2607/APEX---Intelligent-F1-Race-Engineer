"""Clocks.

Code that needs "now" receives a :class:`Clock` instead of calling
``datetime.now()``, so research, replay and tests control time explicitly.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol

from apex.core.time import ensure_utc


class Clock(Protocol):
    """Source of the current UTC time."""

    def now(self) -> datetime:
        """Return the current time as an aware UTC datetime."""
        ...


class SystemClock:
    """Wall-clock time from the operating system."""

    def now(self) -> datetime:
        """Return the current wall-clock time in UTC."""
        return datetime.now(UTC)


class ManualClock:
    """A clock that only moves when told to; time never goes backwards.

    Args:
        start: Initial time (must be timezone-aware).
    """

    def __init__(self, start: datetime) -> None:
        """Start the clock at ``start``."""
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        """Return the current manual time."""
        return self._now

    def advance(self, delta: timedelta) -> None:
        """Move the clock forward.

        Args:
            delta: Non-negative amount of time to advance.

        Raises:
            ValueError: If ``delta`` is negative.
        """
        if delta < timedelta(0):
            raise ValueError("a clock cannot move backwards")
        self._now += delta

    def set(self, value: datetime) -> None:
        """Jump to ``value``.

        Args:
            value: New time; must not be earlier than the current time.

        Raises:
            ValueError: If ``value`` is naive or earlier than the current time.
        """
        new = ensure_utc(value)
        if new < self._now:
            raise ValueError("a clock cannot move backwards")
        self._now = new
