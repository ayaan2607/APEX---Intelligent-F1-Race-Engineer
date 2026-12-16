"""Which advice is in force, and what became of the rest (decision V2).

Stored advice is never changed. What happens to it afterwards is a list of
:class:`StatusChange`:

``in force``
    Issued, and the newest there is.
``replaced``
    Newer advice was issued.
``followed``
    It said to stop, and the car entered the pits on that lap. A live feed reports a stop only
    after the car has left the pits again, so this can come after the advice has expired.
``expired``
    Its lap is over, or no newer information came for too long.
``withdrawn``
    Its basis is gone: the data were corrected or interrupted, the car stopped although it was
    told to stay out, or no advice is possible any more.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from apex.racestate.state import RaceState
from apex.recommendation.record import ISSUED, Recommendation
from apex.recommendation.triggers import ACT_WITHIN, GREEN, condition
from apex.strategy.optimiser import stops_next

IN_FORCE, REPLACED, FOLLOWED, EXPIRED, WITHDRAWN = (
    "in_force",
    "replaced",
    "followed",
    "expired",
    "withdrawn",
)
STATUSES = (IN_FORCE, REPLACED, FOLLOWED, EXPIRED, WITHDRAWN)
GRACE = timedelta(seconds=30)
"""Advice outlives the expected end of its lap by this long, so that newer advice can follow."""
SLOW_GRACE = timedelta(seconds=120)
"""The same while the track is not green: such a lap takes longer than the last one."""
NO_LAP = timedelta(seconds=120)
"""Life of advice for a car without a lap time."""


@dataclass(frozen=True)
class StatusChange:
    """One recommendation got another status.

    Attributes:
        record: The recommendation.
        status: One of :data:`STATUSES`.
        at: When.
        reason: Why.
        asked_at: When the message arrived that called for the advice (``in_force`` only).
        valid_until: When it expires without newer advice (``in_force`` only).
        act_by: Latest moment to call the car in, estimated from its last lap time
            (``in_force`` only, when a stop is advised).
    """

    record: Recommendation
    status: str
    at: datetime
    reason: str
    asked_at: datetime | None = None
    valid_until: datetime | None = None
    act_by: datetime | None = None


def stopping(record: Recommendation) -> tuple[str, ...]:
    """The cars the advice calls in on the next lap."""
    if record.status != ISSUED:
        return ()
    best = record.alternatives[0]
    cars = [c["driver_id"] for c in best.detail.get("cars", ())] or list(record.drivers)
    return tuple(d for d, p in zip(cars, best.plan, strict=True) if stops_next(p, record.lap))


def next_crossing(state: RaceState, driver_id: str) -> datetime | None:
    """When the car should cross the line next, going by its last lap (an estimate)."""
    car = state.cars.get(driver_id)
    if car is None:
        return None
    last = car.line_times.get(car.laps_completed)
    before = car.line_times.get(car.laps_completed - 1)
    return None if last is None or before is None else last + (last - before)


class AdviceDesk:
    """Keeps the advice in force for one car or one team.

    Args:
        on_change: Receives every change of status.
    """

    def __init__(self, on_change: Callable[[StatusChange], None]) -> None:
        """Start without advice."""
        self._on_change = on_change
        self.restart()

    def restart(self) -> None:
        """Forget everything."""
        self.current: Recommendation | None = None
        self.previous: Recommendation | None = None
        self.valid_until: datetime | None = None
        self.act_by: datetime | None = None
        self._calls: dict[tuple[str, int], Recommendation] = {}
        """The latest call for each car and lap, kept for stops that are reported late."""

    def issue(
        self, record: Recommendation, state: RaceState, asked_at: datetime, at: datetime
    ) -> None:
        """Take in a new record. One that withholds advice ends the advice in force."""
        if record.status != ISSUED:
            self.end(WITHDRAWN, f"no advice: {record.withheld_reason}", at)
            self.previous = None
            return
        self.end(REPLACED, "newer advice", at)
        calls = stopping(record)
        crossings = [c for d in (calls or record.drivers) if (c := next_crossing(state, d))]
        expected = min((c for c in crossings if c > at), default=None)
        self.current = self.previous = record
        for driver in record.drivers:
            car = state.cars.get(driver)
            lap = (record.lap if car is None else car.laps_completed) + 1
            self._calls.pop((driver, lap), None)
            if driver in calls:
                self._calls[(driver, lap)] = record
        green = condition(record.race_state.get("track_status", GREEN)) == GREEN
        grace = GRACE if green else SLOW_GRACE
        self.valid_until = at + NO_LAP if expected is None else expected + grace
        self.act_by = expected - ACT_WITHIN if calls and expected is not None else None
        self._on_change(
            StatusChange(
                record,
                IN_FORCE,
                at,
                ", ".join(record.triggers),
                asked_at,
                self.valid_until,
                self.act_by,
            )
        )

    def end(self, status: str, reason: str, at: datetime) -> None:
        """End the advice in force, if there is any."""
        if self.current is None:
            return
        record, self.current = self.current, None
        self.valid_until = self.act_by = None
        self._on_change(StatusChange(record, status, at, reason))

    def lap_over(self, driver_id: str, at: datetime) -> None:
        """One of our cars completed a lap: a call for that lap is out of date."""
        if self.current is not None and driver_id in stopping(self.current):
            self.end(EXPIRED, f"{driver_id} completed the lap, no stop reported", at)

    def pitted(self, driver_id: str, lap: int, at: datetime) -> None:
        """One of our cars entered the pits on ``lap``; known since ``at``."""
        call = self._calls.get((driver_id, lap))
        reason = f"{driver_id} entered the pits on lap {lap}"
        if call is not None and call is self.current:
            self.end(FOLLOWED, reason, at)
        else:
            if call is not None:
                self._on_change(StatusChange(call, FOLLOWED, at, reason))
            self.end(WITHDRAWN, reason, at)
        self.previous = None
        self._calls = {k: r for k, r in self._calls.items() if k[0] != driver_id}

    def advance(self, now: datetime) -> None:
        """Let time pass."""
        if self.valid_until is not None and now > self.valid_until:
            self.end(EXPIRED, "no newer information", now)

    def distrust(self, reason: str, at: datetime) -> None:
        """The basis of the advice is wrong: end it and do not build on its plan."""
        if self.current is not None:
            self._calls = {k: r for k, r in self._calls.items() if r is not self.current}
        self.end(WITHDRAWN, reason, at)
        self.previous = None


__all__ = [
    "EXPIRED",
    "FOLLOWED",
    "IN_FORCE",
    "REPLACED",
    "STATUSES",
    "WITHDRAWN",
    "AdviceDesk",
    "StatusChange",
    "next_crossing",
    "stopping",
]
