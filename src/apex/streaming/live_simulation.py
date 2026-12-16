"""Runs a :class:`LiveSession` on the simulated feed or on a recording, in race time."""

from __future__ import annotations

import heapq
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path

from apex.ingestion.live_events import Snapshot
from apex.streaming.live_recording import read_inputs
from apex.streaming.live_session import FetchFailed, Input, LinkChange, LiveSession
from apex.streaming.live_simulator import Faults, SimulatedOpenF1, deliver, outages

ANSWER = timedelta(seconds=1)
"""How long a simulated REST answer takes."""
BEFORE = timedelta(seconds=30)
"""APEX connects this long before the first message."""
SETTLE = timedelta(seconds=90)
"""Time after the last message for what is still missing to be noticed."""

Pace = Callable[[datetime], None]


@dataclass
class SimulationResult:
    """How a simulated session went.

    Attributes:
        took_s: Computing time of every input, in seconds (advice included, if any).
        recovered_s: For each connection loss, seconds from its end until everything
            missed had been fetched.
    """

    took_s: list[float] = field(default_factory=list)
    recovered_s: list[float] = field(default_factory=list)


def simulate(
    session: LiveSession,
    server: SimulatedOpenF1,
    faults: Faults,
    pace: Pace | None = None,
    join_after: timedelta = timedelta(0),
) -> SimulationResult:
    """Send a whole session through ``session``.

    Args:
        session: The live session.
        server: The simulated server.
        faults: What goes wrong on the way.
        pace: Called with the race time before each input, e.g. to wait.
        join_after: Connect only this long after the first message, as when APEX is
            started during a race.
    """
    number = count()
    waiting: list[tuple[datetime, int, Input]] = []
    down = outages(server, faults)
    begin = server.begin + join_after if join_after else server.begin - BEFORE

    def put(at: datetime, item: Input) -> None:
        heapq.heappush(waiting, (at, next(number), item))

    put(begin, LinkChange(True, "connected"))
    for start, end in down:
        put(start, LinkChange(False, "simulated connection loss"))
        put(end, LinkChange(True, "connected again"))
    for delivery in deliver(server, faults):
        if delivery.arrival >= begin:
            put(delivery.arrival, delivery.message)

    def answer(now: datetime) -> None:
        for wanted in session.take_wanted():
            at = now + ANSWER
            if any(a <= t < b for a, b in down for t in (now, at)):
                put(at, FetchFailed(wanted.topic, "simulated connection loss"))
                continue
            records = server.query(wanted.topic, now)
            put(at, Snapshot(wanted.topic, records, wanted.after_id))

    result = SimulationResult()
    back: datetime | None = None

    def run() -> None:
        nonlocal back
        while waiting:
            at, _, item = waiting[0]
            # Requests are made between arrivals: answer them before moving on.
            if session.now is not None and session.now + timedelta(seconds=1) <= at:
                if pace is not None:
                    pace(session.now + timedelta(seconds=1))
                session.advance(session.now + timedelta(seconds=1))
                answer(session.now)
                continue
            heapq.heappop(waiting)
            if pace is not None:
                pace(at)
            started = time.perf_counter()
            session.receive(item, at)
            result.took_s.append(time.perf_counter() - started)
            if isinstance(item, LinkChange):
                back = at if item.up and down and at > begin else None
            elif back is not None and session.link.caught_up:
                result.recovered_s.append((at - back).total_seconds())
                back = None
            answer(at)

    run()
    assert session.now is not None
    session.advance(max(session.now, server.end) + SETTLE)
    session.ask_again()
    answer(session.now)
    run()
    session.advance(session.now + SETTLE)
    return result


def play_recording(session: LiveSession, path: Path, pace: Pace | None = None) -> int:
    """Send a recording through ``session``; return the number of inputs."""
    inputs = 0
    for at, item in read_inputs(path):
        if pace is not None:
            pace(at)
        session.receive(item, at)
        session.take_wanted()  # the answers are in the recording
        inputs += 1
    return inputs


__all__ = ["SimulationResult", "play_recording", "simulate"]
