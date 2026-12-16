"""A race as it becomes known: the race state and its lap table, moved forward in time.

Replay and live mode feed events in the order they became available; whoever decides asks
:meth:`RaceFeed.table` for the lap table as known at that moment. The same engine, reducer
and feature code as in research mode are used, so a finished lap has the same row here and
in the feature store.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

import polars as pl

from apex.domain.events import EventEnvelope
from apex.domain.values import Derived, Observed
from apex.features.laps import LapRowBuilder, PitSource, SessionContext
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

    def track_status(self) -> str:
        """Track status now (``unknown`` before the first message)."""
        status = self.state.track_status
        return status.value.value if isinstance(status, Observed | Derived) else "unknown"

    def retired(self) -> frozenset[str]:
        """Cars known to be out."""
        cars = self.state.cars.values()
        return frozenset(c.driver_id for c in cars if c.retired_utc is not None)


__all__ = ["RaceFeed"]
