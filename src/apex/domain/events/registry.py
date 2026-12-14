"""Mapping from event type to payload class, and the discriminated payload union."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from apex.domain.events.payloads import (
    CarRetired,
    DataGapDetected,
    Heartbeat,
    IntervalUpdate,
    LapCompleted,
    Overtake,
    Payload,
    PenaltyIssued,
    PenaltyServed,
    PitEntry,
    PitExit,
    PositionChanged,
    RaceControlMessage,
    SectorCompleted,
    SessionStatusChanged,
    StintStarted,
    TelemetryBatch,
    TrackStatusChanged,
    WeatherObserved,
)
from apex.domain.events.types import EventType

PAYLOAD_TYPES: dict[EventType, type[Payload]] = {
    EventType.SESSION_STATUS_CHANGED: SessionStatusChanged,
    EventType.TRACK_STATUS_CHANGED: TrackStatusChanged,
    EventType.RACE_CONTROL_MESSAGE: RaceControlMessage,
    EventType.LAP_COMPLETED: LapCompleted,
    EventType.SECTOR_COMPLETED: SectorCompleted,
    EventType.POSITION_CHANGED: PositionChanged,
    EventType.INTERVAL_UPDATE: IntervalUpdate,
    EventType.PIT_ENTRY: PitEntry,
    EventType.PIT_EXIT: PitExit,
    EventType.STINT_STARTED: StintStarted,
    EventType.PENALTY_ISSUED: PenaltyIssued,
    EventType.PENALTY_SERVED: PenaltyServed,
    EventType.CAR_RETIRED: CarRetired,
    EventType.WEATHER_OBSERVED: WeatherObserved,
    EventType.OVERTAKE: Overtake,
    EventType.TELEMETRY_BATCH: TelemetryBatch,
    EventType.DATA_GAP_DETECTED: DataGapDetected,
    EventType.HEARTBEAT: Heartbeat,
}

AnyPayload = Annotated[
    SessionStatusChanged
    | TrackStatusChanged
    | RaceControlMessage
    | LapCompleted
    | SectorCompleted
    | PositionChanged
    | IntervalUpdate
    | PitEntry
    | PitExit
    | StintStarted
    | PenaltyIssued
    | PenaltyServed
    | CarRetired
    | WeatherObserved
    | Overtake
    | TelemetryBatch
    | DataGapDetected
    | Heartbeat,
    Field(discriminator="kind"),
]
"""Any payload, selected by its ``kind`` field when deserialising."""


def payload_event_type(payload: Payload) -> EventType:
    """Return the event type of a payload instance.

    Args:
        payload: A concrete payload.

    Returns:
        Its :class:`EventType`.

    Raises:
        TypeError: If the payload class is not registered.
    """
    for event_type, cls in PAYLOAD_TYPES.items():
        if type(payload) is cls:
            return event_type
    raise TypeError(f"{type(payload).__name__} is not a registered payload")
