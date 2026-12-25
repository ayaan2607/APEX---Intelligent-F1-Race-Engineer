"""Storage of live runs (``live.live_run``, ``live.live_event``)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, insert, update
from sqlalchemy.dialects.postgresql import insert as once

from apex.domain.events import EventEnvelope
from apex.storage.schema import live_event, live_run

_CHUNK = 500


def start_run(engine: Engine, values: Mapping[str, Any]) -> None:
    """Store a run that has just begun."""
    with engine.begin() as connection:
        connection.execute(insert(live_run).values(stats={}, problems=[], **values))


def update_run(engine: Engine, run_id: uuid.UUID, values: Mapping[str, Any]) -> None:
    """Update the summary of a run."""
    with engine.begin() as connection:
        connection.execute(update(live_run).where(live_run.c.run_id == run_id).values(**values))


class EventWriter:
    """Writes the changes of a run's events in the order received."""

    def __init__(self, engine: Engine, run_id: uuid.UUID) -> None:
        """Write for ``run_id``, which must be stored already."""
        self._engine, self._run_id = engine, run_id
        self._rows: list[dict[str, Any]] = []
        self.written = 0
        self._seq = 0

    def add(
        self,
        received: Iterable[EventEnvelope],
        withdrawn: Sequence[uuid.UUID],
        at: datetime,
    ) -> None:
        """Keep changes for the next :meth:`flush`."""
        for event in received:
            self._row(
                at,
                "received",
                event.event_id,
                event_type=event.event_type.value,
                driver_id=event.driver_id,
                lap=event.lap,
                event_time_utc=event.event_time_utc,
                available_at_utc=event.available_at_utc,
                source_endpoint=event.source.endpoint,
                quality=sorted(flag.value for flag in event.quality),
                payload=event.payload.model_dump(mode="json"),
                payload_sha256=event.payload_fingerprint(),
            )
        for event_id in withdrawn:
            self._row(at, "withdrawn", event_id, quality=[])

    def _row(self, at: datetime, change: str, event_id: uuid.UUID, **values: Any) -> None:
        self._seq += 1
        row: dict[str, Any] = {c.name: None for c in live_event.columns}
        row.update(
            run_id=self._run_id,
            seq=self._seq,
            received_at=at,
            change=change,
            event_id=event_id,
            **values,
        )
        self._rows.append(row)

    def flush(self) -> None:
        """Write what has been kept. It stays kept when that fails."""
        if not self._rows:
            return
        with self._engine.begin() as connection:
            for start in range(0, len(self._rows), _CHUNK):
                rows = self._rows[start : start + _CHUNK]
                # A write whose answer was lost may have been carried out already.
                connection.execute(once(live_event).on_conflict_do_nothing(), rows)
        self.written += len(self._rows)
        self._rows = []


__all__ = ["EventWriter", "start_run", "update_run"]
