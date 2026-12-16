"""How trustworthy the live feed is right now (decision L5).

Every second the problems of the feed are worked out from what has arrived: a lost
connection, data types that have gone quiet, cars without a lap, and data that other records
prove but that is missing. Each problem is logged when it appears and when it ends. Nothing
is filled in.

Race control, pit stops and stints come at irregular times, so silence says nothing about
them. They are checked by fetching everything again every two minutes.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from apex.ingestion.live_events import Hole
from apex.racestate.gaps import session_running_since
from apex.racestate.state import RaceState

CONNECTION, CATCHING_UP, SILENT, LATE, CAR, MISSING = (
    "connection",
    "catching up",
    "silent",
    "late",
    "car",
    "missing",
)

LAPS_LATE, LAPS_SILENT = timedelta(seconds=150), timedelta(minutes=4)
WEATHER_LATE, WEATHER_SILENT = timedelta(seconds=120), timedelta(minutes=3)
FEED_SILENT = timedelta(seconds=60)
CAR_SILENT = timedelta(minutes=4)
RECENT_LAPS = 2
"""A missing lap of our own car stops advice for this many laps."""


@dataclass(frozen=True)
class Problem:
    """Something wrong with the feed.

    Attributes:
        kind: One of the constants of this module.
        subject: The data type, car or data concerned.
        detail: What is wrong.
        driver_id: The car, if it concerns one.
        lap: The lap, if it concerns one.
    """

    kind: str
    subject: str
    detail: str
    driver_id: str | None = None
    lap: int | None = None

    @property
    def key(self) -> tuple[str, str]:
        """What makes it the same problem a second later."""
        return (self.kind, self.subject)


@dataclass
class LoggedProblem:
    """A problem with when it was noticed and when it ended (``None``: still there)."""

    problem: Problem
    since: datetime
    until: datetime | None = None


@dataclass
class Link:
    """The connection.

    Attributes:
        up: Whether it is connected.
        caught_up: Whether everything missed while it was down has been fetched.
        reason: Why it is up or down.
        since: Since when.
    """

    up: bool = False
    caught_up: bool = False
    reason: str = "not connected yet"
    since: datetime | None = None


def _quiet(
    subject: str,
    last: datetime | None,
    start: datetime,
    now: datetime,
    limits: Sequence[timedelta],
) -> Iterable[Problem]:
    late, silent = limits
    quiet = now - (start if last is None else max(last, start))
    if quiet > silent:
        yield Problem(SILENT, subject, f"no {subject} for {quiet.total_seconds():.0f} s")
    elif quiet > late:
        yield Problem(LATE, subject, f"no {subject} for {quiet.total_seconds():.0f} s")


def problems(
    state: RaceState,
    link: Link,
    holes: Iterable[Hole],
    last_message: datetime | None,
    silent_cars: Mapping[str, datetime],
    now: datetime,
) -> list[Problem]:
    """Every problem at ``now``.

    Args:
        state: Race state.
        link: The connection.
        holes: Missing data that has had time to arrive.
        last_message: When the last message arrived.
        silent_cars: Cars already reported as silent, and since when.
        now: Current time.
    """
    found = []
    if not link.up:
        found.append(Problem(CONNECTION, "connection", link.reason))
    elif not link.caught_up:
        found.append(Problem(CATCHING_UP, "connection", "fetching what was missed"))
    running = session_running_since(state)
    if running is not None:
        cars = state.cars.values()
        crossings = {c.driver_id: max(c.line_times.values()) for c in cars if c.line_times}
        newest = max(crossings.values(), default=None)
        found.extend(_quiet("laps", newest, running, now, (LAPS_LATE, LAPS_SILENT)))
        seen = state.stream_last_seen.get("openf1/weather")
        found.extend(_quiet("weather", seen, running, now, (WEATHER_LATE, WEATHER_SILENT)))
        silent_for = now - max(last_message or running, running)
        if silent_for > FEED_SILENT:
            text = f"no message for {silent_for.total_seconds():.0f} s"
            found.append(Problem(SILENT, "feed", text))
        # Compared with the other cars: when all are quiet, the laps are what is missing.
        for car in cars:
            seen_at = crossings.get(car.driver_id)
            reported = silent_cars.get(car.driver_id)
            quiet = (newest or running) - max(seen_at or running, running)
            still = reported is not None and (seen_at is None or seen_at < reported)
            if car.retired_utc is None and (quiet > CAR_SILENT or still):
                text = "no lap completed for over 4 minutes"
                found.append(Problem(CAR, car.driver_id, text, car.driver_id))
    for hole in holes:
        subject = f"{hole.kind} {hole.driver_id} {hole.lap}"
        found.append(Problem(MISSING, subject, hole.detail, hole.driver_id, hole.lap))
    return found


def why_no_advice(
    current: Iterable[Problem], drivers: Sequence[str], state: RaceState
) -> str | None:
    """Why the feed is not good enough to advise ``drivers`` now (``None``: it is)."""
    for problem in current:
        mine = problem.driver_id in drivers
        if problem.kind == CONNECTION:
            return f"live data interrupted: {problem.detail}"
        if problem.kind == CATCHING_UP:
            return "live data interrupted: fetching what was missed"
        if problem.kind == SILENT and problem.subject in ("feed", "laps"):
            return f"live data too old: {problem.detail}"
        if problem.kind == CAR and mine:
            return f"live data too old: {problem.driver_id}: {problem.detail}"
        if problem.kind == MISSING and mine and problem.driver_id is not None:
            car = state.cars.get(problem.driver_id)
            done = car.laps_completed if car is not None else 0
            recent = (problem.lap or 0) > done - RECENT_LAPS
            if recent or problem.subject.startswith("stint"):
                return f"live data incomplete: {problem.subject}: {problem.detail}"
    return None


class HealthLog:
    """Remembers every problem with its start and end."""

    def __init__(self) -> None:
        """Start without problems."""
        self.entries: list[LoggedProblem] = []
        self._open: dict[tuple[str, str], LoggedProblem] = {}

    @property
    def current(self) -> list[Problem]:
        """The problems there are now."""
        return [entry.problem for entry in self._open.values()]

    @property
    def silent_cars(self) -> dict[str, datetime]:
        """Cars reported as silent, and since when."""
        return {key[1]: e.since for key, e in self._open.items() if key[0] == CAR}

    def update(self, found: Iterable[Problem], now: datetime) -> list[LoggedProblem]:
        """Take in the problems at ``now``; return those that began or ended."""
        by_key = {p.key: p for p in found}
        news = []
        for key in [k for k in self._open if k not in by_key]:
            entry = self._open.pop(key)
            entry.until = now
            news.append(entry)
        for key, problem in by_key.items():
            entry = self._open.get(key) or LoggedProblem(problem, now)
            if key not in self._open:
                self._open[key] = entry
                self.entries.append(entry)
                news.append(entry)
            entry.problem = problem
        return news


__all__ = [
    "CAR",
    "CATCHING_UP",
    "CONNECTION",
    "LATE",
    "MISSING",
    "SILENT",
    "HealthLog",
    "Link",
    "LoggedProblem",
    "Problem",
    "problems",
    "why_no_advice",
]
