"""Reads and writes of ``live.event_log``.

Events are stored with their full envelope and payload as JSON. Reading an event
back re-validates it, which re-checks its deterministic ``event_id`` and the
stored payload hash, so a modified row cannot pass as the original event.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import Connection, delete, insert, select

from apex.domain.events import EventEnvelope
from apex.storage.schema import event_log

_CHUNK = 1000


class EventLogIntegrityError(RuntimeError):
    """A stored event does not match its recorded payload hash."""


def event_row(
    event: EventEnvelope, *, generator: str, generator_version: int, run_id: uuid.UUID
) -> dict[str, Any]:
    """Return the ``live.event_log`` row of an event.

    Args:
        event: A canonical event.
        generator: Name of the code that produced it.
        generator_version: Version of that code.
        run_id: Ingestion run writing it.

    Returns:
        Column values.
    """
    return {
        "season": int(event.session_id[:4]),
        "event_id": event.event_id,
        "session_id": event.session_id,
        "event_type": event.event_type.value,
        "schema_version": event.schema_version,
        "driver_id": event.driver_id,
        "lap": event.lap,
        "event_time_utc": event.event_time_utc,
        "available_at_utc": event.available_at_utc,
        "ingest_time_utc": event.ingest_time_utc,
        "source_time": event.source_time,
        "source_provider": event.source.provider.value,
        "source_endpoint": event.source.endpoint,
        "source_record_ref": event.source.record_ref,
        "source_sequence": event.source.sequence,
        "mode": event.mode.value,
        "quality": sorted(flag.value for flag in event.quality),
        "payload": event.payload.model_dump(mode="json"),
        "payload_sha256": event.payload_fingerprint(),
        "generator": generator,
        "generator_version": generator_version,
        "ingestion_run_id": run_id,
    }


def row_event(row: Any) -> EventEnvelope:
    """Rebuild an event from its stored row.

    Args:
        row: A ``live.event_log`` row mapping.

    Returns:
        The validated event.

    Raises:
        EventLogIntegrityError: If the payload does not match its stored hash.
        pydantic.ValidationError: If the row is not a valid event (including an
            ``event_id`` that does not match the natural key).
    """
    event = EventEnvelope.model_validate(
        {
            "event_id": row["event_id"],
            "schema_version": row["schema_version"],
            "event_type": row["event_type"],
            "session_id": row["session_id"],
            "driver_id": row["driver_id"],
            "lap": row["lap"],
            "event_time_utc": row["event_time_utc"],
            "available_at_utc": row["available_at_utc"],
            "ingest_time_utc": row["ingest_time_utc"],
            "source_time": row["source_time"],
            "source": {
                "provider": row["source_provider"],
                "endpoint": row["source_endpoint"],
                "record_ref": row["source_record_ref"],
                "sequence": row["source_sequence"],
            },
            "mode": row["mode"],
            "quality": frozenset(row["quality"]),
            "payload": row["payload"],
        }
    )
    if event.payload_fingerprint() != row["payload_sha256"]:
        raise EventLogIntegrityError(f"event {row['event_id']} does not match its payload hash")
    return event


def insert_events(connection: Connection, rows: Sequence[dict[str, Any]]) -> None:
    """Insert event rows in chunks."""
    for start in range(0, len(rows), _CHUNK):
        connection.execute(insert(event_log), list(rows[start : start + _CHUNK]))


def delete_session_events(connection: Connection, session_id: str, generator: str) -> int:
    """Delete the events one generator produced for a session.

    Args:
        connection: Open connection (inside the caller's transaction).
        session_id: Session.
        generator: Only rows of this generator are deleted.

    Returns:
        Rows deleted.
    """
    season = int(session_id[:4])
    result = connection.execute(
        delete(event_log).where(
            event_log.c.season == season,
            event_log.c.session_id == session_id,
            event_log.c.generator == generator,
        )
    )
    return int(result.rowcount or 0)


def load_session_events(connection: Connection, session_id: str) -> list[EventEnvelope]:
    """Read and validate every stored event of a session, in event-time order.

    Args:
        connection: Open connection.
        session_id: Session.

    Returns:
        Events.
    """
    season = int(session_id[:4])
    rows = (
        connection.execute(
            select(event_log)
            .where(event_log.c.season == season, event_log.c.session_id == session_id)
            .order_by(event_log.c.event_time_utc, event_log.c.event_id)
        )
        .mappings()
        .all()
    )
    return [row_event(row) for row in rows]


def events_sha256(events: Iterable[EventEnvelope]) -> str:
    """Hash a set of events independently of order and of ingestion time.

    Each event contributes its ID, payload hash, times, lap, driver, source and
    quality flags; lines are sorted before hashing.

    Args:
        events: Events.

    Returns:
        Hex SHA-256.
    """
    lines = sorted(
        "|".join(
            (
                str(e.event_id),
                e.payload_fingerprint(),
                e.event_time_utc.isoformat(),
                e.available_at_utc.isoformat(),
                str(e.lap),
                str(e.driver_id),
                f"{e.source.provider}/{e.source.endpoint}",
                ",".join(sorted(e.quality)),
                e.mode,
            )
        )
        for e in events
    )
    digest = hashlib.sha256()
    for line in lines:
        digest.update(line.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


__all__ = [
    "EventLogIntegrityError",
    "delete_session_events",
    "event_row",
    "events_sha256",
    "insert_events",
    "load_session_events",
    "row_event",
]
