"""Canonical event types."""

from __future__ import annotations

from enum import StrEnum


class EventType(StrEnum):
    """Every kind of event the race-state engine accepts."""

    SESSION_STATUS_CHANGED = "session_status_changed"
    TRACK_STATUS_CHANGED = "track_status_changed"
    RACE_CONTROL_MESSAGE = "race_control_message"
    LAP_COMPLETED = "lap_completed"
    SECTOR_COMPLETED = "sector_completed"
    POSITION_CHANGED = "position_changed"
    INTERVAL_UPDATE = "interval_update"
    PIT_ENTRY = "pit_entry"
    PIT_EXIT = "pit_exit"
    STINT_STARTED = "stint_started"
    PENALTY_ISSUED = "penalty_issued"
    PENALTY_SERVED = "penalty_served"
    CAR_RETIRED = "car_retired"
    WEATHER_OBSERVED = "weather_observed"
    OVERTAKE = "overtake"
    TELEMETRY_BATCH = "telemetry_batch"
    DATA_GAP_DETECTED = "data_gap_detected"
    HEARTBEAT = "heartbeat"
