"""A replay that asks for advice along the way (decisions R4 and R5).

The same listener follows a :class:`~apex.streaming.race_replay.RaceReplay` and a
:class:`~apex.streaming.live_session.LiveSession`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Engine, select

from apex.domain.events import EventEnvelope
from apex.features.feed import RaceFeed
from apex.features.laps import SessionContext
from apex.recommendation.adviser import Adviser
from apex.recommendation.record import CAR, TEAM, Recommendation
from apex.recommendation.triggers import Watcher
from apex.storage import schema
from apex.storage.repositories.event_log import load_session_events
from apex.streaming.race_replay import Tick


@dataclass
class Subject:
    """Who is advised: one car, or a team's two cars."""

    drivers: tuple[str, ...]
    team_id: str | None = None
    watcher: Watcher = field(init=False)

    def __post_init__(self) -> None:
        """Start watching."""
        if len(self.drivers) != (1 if self.team_id is None else 2):
            raise ValueError("a car is one driver, a team is two")
        self.restart()

    def restart(self) -> None:
        """Forget everything seen."""
        self.watcher = Watcher(self.drivers)


class AdviceListener:
    """Turns triggers into recommendations during a replay.

    Args:
        adviser: Models and settings.
        subjects: Who is advised.
        on_advice: Receives each recommendation as it is issued.
        laps: First and last lap (completed by our car) to advise on.

    Attributes:
        gate: Asked before advising: why the data is not good enough for these cars, or
            ``None``. Live mode sets it; a replay has no such doubts.
    """

    def __init__(
        self,
        adviser: Adviser,
        subjects: Sequence[Subject],
        on_advice: Callable[[Recommendation], None],
        laps: tuple[int, int] | None = None,
    ) -> None:
        """Advise ``subjects`` from now on."""
        self.adviser, self.subjects, self.on_advice = adviser, list(subjects), on_advice
        self.laps = laps or (1, adviser.total_laps - 2)
        self.gate: Callable[[tuple[str, ...]], str | None] | None = None

    def restart(self) -> None:
        """The replay starts again."""
        for subject in self.subjects:
            subject.restart()

    def before(self, feed: RaceFeed, moment: datetime, skipping: bool) -> None:
        """Answer what has waited long enough before later events arrive."""
        for subject in self.subjects:
            due = subject.watcher.due
            if due is not None and due < moment:
                triggers = subject.watcher.take(completed=False)
                if not skipping:
                    self._advise(feed, subject, due, triggers)

    def after(self, feed: RaceFeed, tick: Tick) -> None:
        """Look for triggers; advise at once when our car completed a lap."""
        for subject in self.subjects:
            watcher = subject.watcher
            completed = watcher.observe(feed.state, feed.track_status(), tick.events, tick.moment)
            if completed:
                triggers = watcher.take(completed=True)
                if not tick.skipping:
                    self._advise(feed, subject, tick.moment, triggers)

    def _advise(
        self, feed: RaceFeed, subject: Subject, now: datetime, triggers: tuple[str, ...]
    ) -> None:
        lap, lead = subject.watcher.lap, subject.watcher.lead
        if lead is None or not self.laps[0] <= lap <= self.laps[1]:
            return
        doubt = self.gate(subject.drivers) if self.gate is not None else None
        if doubt is not None:
            kind = CAR if subject.team_id is None else TEAM
            cars = (lead, *(d for d in subject.drivers if d != lead))
            record = self.adviser.withhold(feed, kind, subject.team_id, cars, now, triggers, doubt)
        elif subject.team_id is None:
            record = self.adviser.car(feed, lead, now, triggers)
        else:
            one, two = subject.drivers
            record = self.adviser.team(feed, subject.team_id, (one, two), lead, now, triggers)
        self.on_advice(record)


@dataclass(frozen=True)
class StoredRace:
    """A race's events and static facts."""

    events: list[EventEnvelope]
    context: SessionContext

    @property
    def drivers(self) -> list[str]:
        """Entered drivers."""
        return sorted(self.context.teams)


def load_race(engine: Engine, event_id: str) -> StoredRace:
    """Load a stored race.

    Raises:
        LookupError: when its events are not stored.
    """
    session_id = f"{event_id}-R"
    entry, event = schema.session_entry, schema.event
    with engine.connect() as connection:
        events = load_session_events(connection, session_id)
        teams = {
            str(d): str(t)
            for d, t in connection.execute(
                select(entry.c.driver_id, entry.c.team_id).where(entry.c.session_id == session_id)
            )
        }
        circuit = connection.execute(
            select(event.c.circuit_id).where(event.c.event_id == event_id)
        ).scalar()
    if not events or circuit is None:
        raise LookupError(f"no stored events for {session_id}")
    return StoredRace(
        events, SessionContext(session_id, int(event_id[:4]), str(circuit), "R", teams)
    )


def team_subject(race: StoredRace, team_id: str) -> Subject:
    """Both cars of a team.

    Raises:
        LookupError: when the team did not enter two cars.
    """
    cars = [d for d in race.drivers if race.context.teams[d] == team_id]
    if len(cars) != 2:
        raise LookupError(
            f"{team_id} entered {len(cars)} car(s);"
            f" teams: {sorted(set(race.context.teams.values()))}"
        )
    return Subject((cars[0], cars[1]), team_id)


__all__ = ["AdviceListener", "StoredRace", "Subject", "load_race", "team_subject"]
