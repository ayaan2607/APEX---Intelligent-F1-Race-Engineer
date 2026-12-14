"""Canonical event schema shared by historical replay and live ingestion.

See ``docs/architecture/event-schema.md``.
"""

from apex.domain.events.envelope import (
    EVENT_SCHEMA_VERSION,
    EventEnvelope,
    SourceRef,
    compute_event_id,
    make_event,
)
from apex.domain.events.payloads import Payload
from apex.domain.events.registry import PAYLOAD_TYPES, AnyPayload
from apex.domain.events.types import EventType

__all__ = [
    "EVENT_SCHEMA_VERSION",
    "PAYLOAD_TYPES",
    "AnyPayload",
    "EventEnvelope",
    "EventType",
    "Payload",
    "SourceRef",
    "compute_event_id",
    "make_event",
]
