"""The canonical event envelope shared by historical replay and live ingestion.

Time fields:

* ``event_time_utc``: when it happened on track.
* ``available_at_utc``: when the information became knowable. Replay releases
  events by this time, which is what keeps research free of future information.
* ``ingest_time_utc``: when APEX received it.
* ``source_time``: the provider's original timestamp text, preserved unchanged.

``event_id`` is a UUIDv5 of (provider, endpoint, event type, natural key). It is
never supplied by hand: :func:`make_event` computes it and the envelope checks it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from apex.core.ids import KeyPart, deterministic_uuid
from apex.core.time import UtcDatetime
from apex.domain.base import DomainModel
from apex.domain.enums import EventMode, Provider, QualityFlag
from apex.domain.events.payloads import Payload
from apex.domain.events.registry import AnyPayload, payload_event_type
from apex.domain.events.types import EventType
from apex.domain.identifiers import DriverId, SessionId

EVENT_SCHEMA_VERSION = 1
"""Current envelope and payload schema version. Bump when any payload shape changes."""

_ENVELOPE_KEY_FIELDS = frozenset({"session_id", "driver_id", "lap", "event_time_utc"})


class SourceRef(DomainModel):
    """Where an event came from.

    Attributes:
        provider: Data provider.
        endpoint: Provider endpoint or dataset (e.g. ``laps``, ``Session.laps``).
        record_ref: Provider record identifier, if any.
        sequence: Provider sequence number, if the stream has one.
    """

    provider: Provider
    endpoint: Annotated[str, StringConstraints(min_length=1)]
    record_ref: str | None = None
    sequence: int | None = Field(default=None, ge=0)


def compute_event_id(
    *,
    source: SourceRef,
    session_id: str,
    driver_id: str | None,
    lap: int | None,
    event_time_utc: datetime,
    payload: Payload,
) -> uuid.UUID:
    """Compute the deterministic ID of an event.

    Args:
        source: Event source.
        session_id: Session ID.
        driver_id: Driver ID, if driver-scoped.
        lap: Lap number, if any.
        event_time_utc: When the event happened.
        payload: Event payload; its class defines the natural key.

    Returns:
        The event's UUIDv5.
    """
    envelope_values: dict[str, KeyPart] = {
        "session_id": session_id,
        "driver_id": driver_id,
        "lap": lap,
        "event_time_utc": event_time_utc,
    }
    parts: list[KeyPart] = [source.provider, source.endpoint, payload_event_type(payload)]
    for name in type(payload).NATURAL_KEY:
        value = envelope_values[name] if name in _ENVELOPE_KEY_FIELDS else getattr(payload, name)
        parts.extend((name, value))
    return deterministic_uuid(*parts)


class EventEnvelope(DomainModel):
    """A canonical, immutable event."""

    event_id: uuid.UUID
    schema_version: int = Field(ge=1)
    event_type: EventType
    session_id: SessionId
    driver_id: DriverId | None
    lap: int | None = Field(ge=0)
    event_time_utc: UtcDatetime
    available_at_utc: UtcDatetime
    ingest_time_utc: UtcDatetime
    source_time: str | None
    source: SourceRef
    mode: EventMode
    quality: frozenset[QualityFlag] = frozenset()
    payload: AnyPayload

    @model_validator(mode="after")
    def _check_invariants(self) -> Self:
        if self.schema_version != EVENT_SCHEMA_VERSION:
            raise ValueError(
                f"schema_version {self.schema_version} is not the current "
                f"{EVENT_SCHEMA_VERSION}; no upcaster exists for it"
            )
        if payload_event_type(self.payload) is not self.event_type:
            raise ValueError(
                f"payload {type(self.payload).__name__} does not match event_type "
                f"{self.event_type}"
            )
        if self.available_at_utc < self.event_time_utc:
            raise ValueError("available_at_utc must not precede event_time_utc")
        scoped = type(self.payload).DRIVER_SCOPED
        if scoped and self.driver_id is None:
            raise ValueError(f"{self.event_type} events must carry a driver_id")
        if not scoped and self.driver_id is not None:
            raise ValueError(f"{self.event_type} events must not carry a driver_id")
        if type(self.payload).LAP_REQUIRED and self.lap is None:
            raise ValueError(f"{self.event_type} events must carry a lap")
        expected = compute_event_id(
            source=self.source,
            session_id=self.session_id,
            driver_id=self.driver_id,
            lap=self.lap,
            event_time_utc=self.event_time_utc,
            payload=self.payload,
        )
        if self.event_id != expected:
            raise ValueError("event_id does not match the event's natural key")
        return self

    def payload_fingerprint(self) -> str:
        """Return a SHA-256 of the payload content.

        Two events with the same ``event_id`` but different fingerprints are a
        conflicting duplicate (e.g. a source correction) and must not be silently
        dropped by deduplication.

        Returns:
            Hex digest.
        """
        content = json.dumps(
            self.payload.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
        )
        return hashlib.sha256(content.encode("utf-8")).hexdigest()


def make_event(
    payload: Payload,
    *,
    session_id: str,
    event_time_utc: datetime,
    available_at_utc: datetime,
    ingest_time_utc: datetime,
    source: SourceRef,
    mode: EventMode,
    driver_id: str | None = None,
    lap: int | None = None,
    source_time: str | None = None,
    quality: frozenset[QualityFlag] = frozenset(),
) -> EventEnvelope:
    """Build an envelope, computing its type and deterministic ID.

    Args:
        payload: Event payload.
        session_id: Session ID.
        event_time_utc: When it happened (aware datetime).
        available_at_utc: When it became knowable (aware datetime).
        ingest_time_utc: When APEX received it (aware datetime).
        source: Event source.
        mode: LIVE, REPLAY or SIMULATED.
        driver_id: Driver ID for driver-scoped events.
        lap: Lap number, if any.
        source_time: Provider's original timestamp text.
        quality: Quality flags.

    Returns:
        A validated envelope.

    Raises:
        ValueError: If a key time is naive (raised while computing the ID).
        pydantic.ValidationError: If any other invariant fails.
    """
    event_id = compute_event_id(
        source=source,
        session_id=session_id,
        driver_id=driver_id,
        lap=lap,
        event_time_utc=event_time_utc,
        payload=payload,
    )
    return EventEnvelope(
        event_id=event_id,
        schema_version=EVENT_SCHEMA_VERSION,
        event_type=payload_event_type(payload),
        session_id=session_id,
        driver_id=driver_id,
        lap=lap,
        event_time_utc=event_time_utc,
        available_at_utc=available_at_utc,
        ingest_time_utc=ingest_time_utc,
        source_time=source_time,
        source=source,
        mode=mode,
        quality=quality,
        payload=payload,
    )
