"""One valid sample payload per event type, plus an envelope builder for tests."""

from datetime import UTC, datetime, timedelta

from apex.domain.enums import (
    EventMode,
    NominalCompound,
    PenaltyType,
    Provider,
    SessionPhase,
    TrackStatus,
    UnknownReason,
)
from apex.domain.events import EventEnvelope, EventType, Payload, SourceRef, make_event
from apex.domain.events import payloads as p

T0 = datetime(2024, 9, 1, 13, 0, tzinfo=UTC)
SESSION = "2024-16-R"
DRIVER = "max_verstappen"
SOURCE = SourceRef(provider=Provider.FASTF1, endpoint="Session.laps")

SAMPLES: dict[EventType, Payload] = {
    EventType.SESSION_STATUS_CHANGED: p.SessionStatusChanged(
        status=SessionPhase.STARTED, raw_status="Started"
    ),
    EventType.TRACK_STATUS_CHANGED: p.TrackStatusChanged(
        status=TrackStatus.SAFETY_CAR, raw_code="4", raw_message="SCDeployed"
    ),
    EventType.RACE_CONTROL_MESSAGE: p.RaceControlMessage(
        category="Flag",
        message="YELLOW IN TRACK SECTOR 7",
        flag="YELLOW",
        scope="Sector",
        sector=7,
    ),
    EventType.LAP_COMPLETED: p.LapCompleted(
        lap_time_ms=82_345,
        sector_1_ms=None,
        sector_2_ms=30_100,
        sector_3_ms=25_000,
        is_pit_in_lap=False,
        is_pit_out_lap=False,
        deleted=False,
        position=1,
        unknown_reasons={"sector_1_ms": UnknownReason.MISSING_IN_SOURCE_RECORD},
    ),
    EventType.SECTOR_COMPLETED: p.SectorCompleted(sector=2, sector_time_ms=30_100),
    EventType.POSITION_CHANGED: p.PositionChanged(position=2),
    EventType.INTERVAL_UPDATE: p.IntervalUpdate(
        gap_to_leader_ms=None,
        interval_to_ahead_ms=1_200,
        laps_down=1,
        unknown_reasons={"gap_to_leader_ms": UnknownReason.NOT_PROVIDED_BY_SOURCE},
    ),
    EventType.PIT_ENTRY: p.PitEntry(),
    EventType.PIT_EXIT: p.PitExit(pit_lane_duration_ms=21_500, stationary_duration_ms=2_400),
    EventType.STINT_STARTED: p.StintStarted(
        stint_number=2,
        compound=NominalCompound.HARD,
        raw_compound="HARD",
        tyre_age_laps_at_start=0,
        is_new_set=True,
    ),
    EventType.PENALTY_ISSUED: p.PenaltyIssued(
        penalty_type=PenaltyType.TIME,
        seconds=5,
        reason="Track limits",
        source_message="5 SECOND TIME PENALTY FOR CAR 1",
    ),
    EventType.PENALTY_SERVED: p.PenaltyServed(penalty_type=PenaltyType.TIME),
    EventType.CAR_RETIRED: p.CarRetired(
        reason=None, unknown_reasons={"reason": UnknownReason.NOT_PROVIDED_BY_SOURCE}
    ),
    EventType.WEATHER_OBSERVED: p.WeatherObserved(
        air_temp_c=24.5,
        track_temp_c=41.0,
        humidity_pct=55.0,
        pressure_hpa=1012.0,
        rainfall=False,
        wind_speed_mps=1.8,
        wind_direction_deg=240.0,
    ),
    EventType.OVERTAKE: p.Overtake(overtaken_driver_id="lando_norris", position=1),
    EventType.TELEMETRY_BATCH: p.TelemetryBatch(
        window_start_utc=T0,
        window_end_utc=T0 + timedelta(seconds=5),
        sample_count=20,
        mean_speed_kph=230.0,
        max_speed_kph=320.0,
        full_throttle_fraction=0.7,
        braking_fraction=0.1,
        drs_open_fraction=0.0,
    ),
    EventType.DATA_GAP_DETECTED: p.DataGapDetected(
        stream="intervals", detector="cadence_v1", last_seen_utc=T0 - timedelta(seconds=30)
    ),
    EventType.HEARTBEAT: p.Heartbeat(),
}


def build(payload: Payload, **overrides: object) -> EventEnvelope:
    """Build a valid envelope around ``payload``; keyword overrides replace defaults."""
    scoped = type(payload).DRIVER_SCOPED
    kwargs: dict[str, object] = {
        "session_id": SESSION,
        "event_time_utc": T0,
        "available_at_utc": T0 + timedelta(seconds=2),
        "ingest_time_utc": T0 + timedelta(days=400),
        "source": SOURCE,
        "mode": EventMode.REPLAY,
        "driver_id": DRIVER if scoped else None,
        "lap": 5,
        "source_time": "0 days 01:02:03.456000",
    }
    kwargs.update(overrides)
    return make_event(payload, **kwargs)  # type: ignore[arg-type]
