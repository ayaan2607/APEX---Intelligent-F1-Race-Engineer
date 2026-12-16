"""When to recalculate advice during a race (decision R4).

Advice is recalculated each time our car (for a team: the first of its two cars) completes
a lap, and between laps when the track status changes, a car within two places enters the
pits, or this car or one within two places gets a penalty.

Events between laps often come in bursts, so they are collected for :data:`WAIT` of race
time and answered once. All times are race times: playback speed changes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from apex.domain.events import EventEnvelope
from apex.domain.events.types import EventType
from apex.racestate.state import RaceState

WAIT = timedelta(seconds=2)
ACT_WITHIN = timedelta(seconds=20)
"""A car this close to the line can no longer be called in for that lap."""
NEAR_PLACES = 2
LAP = "lap completed"
GREEN = "green"
CONDITIONS = {"safety_car": "safety car", "vsc": "VSC", "vsc_ending": "VSC", "red": "red flag"}


def condition(track_status: str) -> str:
    """Track status as far as strategy is concerned (yellow flags count as green)."""
    return CONDITIONS.get(track_status, "green")


def running_order(state: RaceState) -> list[str]:
    """Cars still running, by laps completed and then by who completed them first."""
    running = [
        c
        for c in state.cars.values()
        if c.retired_utc is None and c.laps_completed in c.line_times
    ]
    running.sort(key=lambda c: (-c.laps_completed, c.line_times[c.laps_completed], c.driver_id))
    return [c.driver_id for c in running]


@dataclass
class Watcher:
    """Watches one car, or both cars of a team.

    Attributes:
        drivers: The cars advised.
        lap: Last lap completed by the first of them.
        pending: What happened since the last advice, waiting until :attr:`due`.
    """

    drivers: tuple[str, ...]
    lap: int = 0
    lead: str | None = None
    status: str = "green"
    pending: list[str] = field(default_factory=list)
    due: datetime | None = None

    def observe(
        self, state: RaceState, track_status: str, batch: Iterable[EventEnvelope], moment: datetime
    ) -> bool:
        """Take in the events of one moment; say whether a lap was completed by our car."""
        completed = False
        found: list[str] = []
        near = self.near(state)
        for event in batch:
            driver = event.driver_id
            if event.event_type is EventType.LAP_COMPLETED:
                if driver in self.drivers and event.lap is not None and event.lap > self.lap:
                    self.lap, self.lead, completed = event.lap, driver, True
            elif event.event_type is EventType.PIT_ENTRY:
                if driver in near and driver not in self.drivers:
                    found.append(f"{driver} entered the pits")
            elif event.event_type is EventType.PENALTY_ISSUED and driver in near:
                found.append(f"penalty for {driver}")
        now = condition(track_status)
        if now != self.status:
            found.append(now if now != "green" else f"green after {self.status}")
            self.status = now
        new = [name for name in found if name not in self.pending]
        if new and self.lap:
            self.pending.extend(new)
            self.due = self.due or moment + WAIT
        return completed

    def take(self, completed: bool) -> tuple[str, ...]:
        """The reasons for advice now; nothing is pending afterwards."""
        names = ([LAP] if completed else []) + self.pending
        self.pending, self.due = [], None
        return tuple(names)

    def near(self, state: RaceState) -> set[str]:
        """Our cars and those within two places of one of them."""
        order = running_order(state)
        near = set(self.drivers)
        for driver in self.drivers:
            if driver in order:
                k = order.index(driver)
                near.update(order[max(0, k - NEAR_PLACES) : k + NEAR_PLACES + 1])
        return near


__all__ = [
    "ACT_WITHIN",
    "GREEN",
    "LAP",
    "NEAR_PLACES",
    "WAIT",
    "Watcher",
    "condition",
    "running_order",
]
