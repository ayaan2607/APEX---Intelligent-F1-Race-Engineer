"""Rate limiter tests, driven by a manual clock."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from apex.core.clock import ManualClock
from apex.core.rate_limit import RateLimit, RateLimiter

START = datetime(2026, 1, 1, tzinfo=UTC)


class FakeSleeper:
    """Advances a manual clock instead of sleeping, and records each wait."""

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock.advance(timedelta(seconds=seconds))


def jolpica_limiter() -> tuple[RateLimiter, ManualClock, FakeSleeper, list[datetime]]:
    clock = ManualClock(START)
    sleeper = FakeSleeper(clock)
    limiter = RateLimiter(
        [RateLimit(4, timedelta(seconds=1)), RateLimit(500, timedelta(hours=1))], clock, sleeper
    )
    return limiter, clock, sleeper, []


def max_in_window(times: list[datetime], window: timedelta) -> int:
    best = 0
    start = 0
    for end, moment in enumerate(times):
        while moment - times[start] >= window:
            start += 1
        best = max(best, end - start + 1)
    return best


def test_burst_of_four_is_immediate_then_waits() -> None:
    limiter, clock, sleeper, _ = jolpica_limiter()
    for _ in range(4):
        limiter.acquire()
    assert sleeper.waits == []
    limiter.acquire()
    assert sleeper.waits == [1.0]
    assert clock.now() == START + timedelta(seconds=1)


def test_never_exceeds_either_limit_over_1200_requests() -> None:
    limiter, clock, _, times = jolpica_limiter()
    for _ in range(1200):
        limiter.acquire()
        times.append(clock.now())
    assert max_in_window(times, timedelta(seconds=1)) <= 4
    assert max_in_window(times, timedelta(hours=1)) <= 500
    # 1200 requests at 500/hour need at least two full hours of waiting.
    assert times[-1] - times[0] >= timedelta(hours=2)


def test_hourly_limit_waits_for_oldest_request_to_expire() -> None:
    clock = ManualClock(START)
    sleeper = FakeSleeper(clock)
    limiter = RateLimiter([RateLimit(3, timedelta(hours=1))], clock, sleeper)
    for _ in range(3):
        limiter.acquire()
    clock.advance(timedelta(minutes=10))
    limiter.acquire()
    assert sleeper.waits == [pytest.approx(3000.0)]


def test_explicit_wait_sleeps_only_for_positive_durations() -> None:
    limiter, _, sleeper, _ = jolpica_limiter()
    limiter.wait(0)
    limiter.wait(2.5)
    assert sleeper.waits == [2.5]


@pytest.mark.parametrize(
    ("max_requests", "period"), [(0, timedelta(seconds=1)), (1, timedelta(0))]
)
def test_invalid_limits_are_rejected(max_requests: int, period: timedelta) -> None:
    with pytest.raises(ValueError, match="must be"):
        RateLimit(max_requests, period)


def test_limiter_needs_a_limit() -> None:
    clock = ManualClock(START)
    with pytest.raises(ValueError, match="at least one"):
        RateLimiter([], clock, FakeSleeper(clock))
