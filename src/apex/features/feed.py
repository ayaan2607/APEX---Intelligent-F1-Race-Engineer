"""A race as it becomes known: the race state and its lap table, moved forward in time.

Replay and live mode feed events in the order they became available; whoever decides asks
:meth:`RaceFeed.table` for the lap table as known at that moment. The same engine, reducer
and feature code as in research mode are used, so a finished lap has the same row here and
in the feature store.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

import polars as pl

from apex.domain.events import EventEnvelope
from apex.domain.events.payloads import LapCompleted
from apex.domain.events.types import EventType
from apex.domain.values import Derived, Observed
from apex.features.laps import LapRowBuilder, PitSource, SessionContext, availability_order
from apex.features.store import to_frame
from apex.racestate import EngineConfig, RaceStateEngine, initial_state
from apex.racestate.state import RaceState


class RaceFeed:
    """Race state and lap table of one session.

    Args:
        context: Static session facts.
        entry_list: Entered drivers.
        pit_source: Whether the session's source has pit records.
    """

    def __init__(
        self, context: SessionContext, entry_list: Iterable[str], pit_source: PitSource
    ) -> None:
        """Start before any event."""
        self.context = context
        self.engine = RaceStateEngine(
            initial_state(context.session_id, entry_list), EngineConfig()
        )
        self.builder = LapRowBuilder(context, pit_source)
        self.now: datetime | None = None

    @property
    def state(self) -> RaceState:
        """The current race state."""
        return self.engine.state

    def apply(self, batch: Iterable[EventEnvelope], moment: datetime) -> None:
        """Apply every event that became available at ``moment``.

        Raises:
            ValueError: if ``moment`` lies before the previous one.
        """
        if self.now is not None and moment < self.now:
            raise ValueError("a race feed only moves forward")
        events = list(batch)
        for event in events:
            self.engine.ingest(event)
        self.engine.flush()
        self.builder.update(self.state, events, moment)
        self.now = moment

    def table(self) -> pl.DataFrame:
        """The lap table as known now."""
        return to_frame(self.builder.rows_known(self.state))

    def frozen(self) -> RaceFeed:
        """The race as it is now, for a calculation that runs while the race goes on."""
        copy = RaceFeed.__new__(RaceFeed)
        copy.context, copy.now = self.context, self.now
        copy.engine, copy.builder = self.engine.fork(), self.builder.fork()
        return copy

    def track_status(self) -> str:
        """Track status now (``unknown`` before the first message)."""
        status = self.state.track_status
        return status.value.value if isinstance(status, Observed | Derived) else "unknown"

    def retired(self) -> frozenset[str]:
        """Cars known to be out."""
        cars = self.state.cars.values()
        return frozenset(c.driver_id for c in cars if c.retired_utc is not None)


@dataclass(frozen=True)
class _Checkpoint:
    moment: datetime | None
    leader_laps: int
    engine: RaceStateEngine
    builder: LapRowBuilder


class LiveFeed(RaceFeed):
    """A race feed whose past can still change (decision L3).

    Live data arrives late, in the wrong order and in corrected versions. After every change
    this feed holds exactly what a replay of the same events would hold: it goes back to the
    last checkpoint before the change and applies the events from there again, in the order
    and with the code of a replay. Checkpoints are kept for every lap of the leader.

    Pit records are taken to exist until a car starts an out-lap without any record of any
    stop; stops are then inferred from out-laps, as for stored races without pit records.

    Args:
        context: Static session facts.
        entry_list: Entered drivers.
    """

    def __init__(self, context: SessionContext, entry_list: Iterable[str]) -> None:
        """Start before any event."""
        super().__init__(context, entry_list, PitSource.RECORDED)
        self._entries = list(entry_list)
        self._events: dict[uuid.UUID, EventEnvelope] = {}
        self._checkpoints: list[_Checkpoint] = []
        self._keep()
        self.reapplied = 0

    def revise(
        self, changed: Iterable[EventEnvelope], withdrawn: Iterable[uuid.UUID] = ()
    ) -> None:
        """Take in new or corrected events and remove withdrawn ones."""
        touched: list[datetime] = []
        for event_id in withdrawn:
            old = self._events.pop(event_id, None)
            if old is not None:
                touched.append(old.available_at_utc)
        for event in changed:
            old = self._events.get(event.event_id)
            if old is not None:
                touched.append(old.available_at_utc)
            self._events[event.event_id] = event
            touched.append(event.available_at_utc)
        if not touched:
            return
        first = min(touched)
        source = self._pit_source()
        if (source is PitSource.INFERRED) != self.builder.inferred:
            super().__init__(self.context, self._entries, source)
            self._checkpoints = []
            self._keep()
        elif self.now is not None and first <= self.now:
            self._go_back(first)
        since = self.now
        waiting = [e for e in self._events.values() if since is None or e.available_at_utc > since]
        for moment, group in groupby(
            availability_order(waiting), key=lambda e: e.available_at_utc
        ):
            batch = list(group)
            self.reapplied += len(batch)
            self.apply(batch, moment)
            if self.state.leader_laps > self._checkpoints[-1].leader_laps:
                self._keep()

    def _pit_source(self) -> PitSource:
        out_lap = False
        for event in self._events.values():
            if event.event_type in (EventType.PIT_ENTRY, EventType.PIT_EXIT):
                return PitSource.RECORDED
            if isinstance(event.payload, LapCompleted) and event.lap is not None:
                out_lap = out_lap or (event.lap > 1 and event.payload.is_pit_out_lap is True)
        return PitSource.INFERRED if out_lap else PitSource.RECORDED

    def _keep(self) -> None:
        self._checkpoints.append(
            _Checkpoint(self.now, self.state.leader_laps, self.engine.fork(), self.builder.fork())
        )

    def _go_back(self, first: datetime) -> None:
        """Return to the last checkpoint before ``first``."""
        while len(self._checkpoints) > 1:
            moment = self._checkpoints[-1].moment
            if moment is not None and moment < first:
                break
            self._checkpoints.pop()
        point = self._checkpoints[-1]
        self.now = point.moment
        self.engine, self.builder = point.engine.fork(), point.builder.fork()


__all__ = ["LiveFeed", "RaceFeed"]
