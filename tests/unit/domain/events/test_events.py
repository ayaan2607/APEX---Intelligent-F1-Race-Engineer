import uuid
from datetime import timedelta

import pytest
from pydantic import ValidationError

from apex.domain.enums import EventMode, PenaltyType, Provider, QualityFlag, UnknownReason
from apex.domain.events import (
    EVENT_SCHEMA_VERSION,
    PAYLOAD_TYPES,
    EventEnvelope,
    EventType,
    Payload,
    SourceRef,
)
from apex.domain.events import payloads as p

from .samples import DRIVER, SAMPLES, T0, build


def test_every_event_type_is_registered_and_sampled() -> None:
    assert set(PAYLOAD_TYPES) == set(EventType)
    assert set(SAMPLES) == set(EventType)
    for event_type, payload in SAMPLES.items():
        assert isinstance(payload, PAYLOAD_TYPES[event_type])


@pytest.mark.parametrize("event_type", list(EventType))
def test_json_round_trip(event_type: EventType) -> None:
    event = build(SAMPLES[event_type], quality=frozenset({QualityFlag.LATE}))
    restored = EventEnvelope.model_validate_json(event.model_dump_json())
    assert restored == event
    assert type(restored.payload) is type(event.payload)
    assert restored.payload_fingerprint() == event.payload_fingerprint()


@pytest.mark.parametrize("event_type", list(EventType))
def test_natural_key_fields_exist(event_type: EventType) -> None:
    cls = PAYLOAD_TYPES[event_type]
    envelope_fields = {"session_id", "driver_id", "lap", "event_time_utc"}
    assert cls.NATURAL_KEY[0] == "session_id"
    for name in cls.NATURAL_KEY:
        assert name in envelope_fields or name in cls.model_fields, name


def test_event_id_is_deterministic_and_ignores_non_key_fields() -> None:
    first = build(SAMPLES[EventType.LAP_COMPLETED])
    later = build(
        SAMPLES[EventType.LAP_COMPLETED],
        ingest_time_utc=T0 + timedelta(days=500),
        available_at_utc=T0 + timedelta(seconds=9),
    )
    assert first.event_id == later.event_id


def test_event_id_changes_with_key_and_source() -> None:
    base = build(SAMPLES[EventType.LAP_COMPLETED])
    assert build(SAMPLES[EventType.LAP_COMPLETED], lap=6).event_id != base.event_id
    assert build(SAMPLES[EventType.LAP_COMPLETED], driver_id="lando_norris").event_id != (
        base.event_id
    )
    other_source = SourceRef(provider=Provider.OPENF1, endpoint="laps")
    assert build(SAMPLES[EventType.LAP_COMPLETED], source=other_source).event_id != (base.event_id)


def test_correction_keeps_id_but_changes_fingerprint() -> None:
    original = SAMPLES[EventType.LAP_COMPLETED]
    assert isinstance(original, p.LapCompleted)
    corrected = original.model_copy(update={"lap_time_ms": 82_999})
    a, b = build(original), build(corrected)
    assert a.event_id == b.event_id
    assert a.payload_fingerprint() != b.payload_fingerprint()


def test_hand_supplied_wrong_event_id_rejected() -> None:
    event = build(SAMPLES[EventType.PIT_ENTRY])
    data = event.model_dump()
    data["event_id"] = uuid.uuid4()
    with pytest.raises(ValidationError, match="natural key"):
        EventEnvelope.model_validate(data)


def test_available_before_event_rejected() -> None:
    with pytest.raises(ValidationError, match="must not precede"):
        build(SAMPLES[EventType.HEARTBEAT], available_at_utc=T0 - timedelta(seconds=1))


def test_naive_times_rejected() -> None:
    # ValidationError is a ValueError subclass; make_event may fail while hashing the key.
    with pytest.raises(ValueError, match="naive"):
        build(SAMPLES[EventType.HEARTBEAT], event_time_utc=T0.replace(tzinfo=None))


def test_driver_scope_enforced() -> None:
    with pytest.raises(ValidationError, match="must carry a driver_id"):
        build(SAMPLES[EventType.PIT_ENTRY], driver_id=None)
    with pytest.raises(ValidationError, match="must not carry a driver_id"):
        build(SAMPLES[EventType.WEATHER_OBSERVED], driver_id=DRIVER)


def test_lap_required_for_lap_events() -> None:
    with pytest.raises(ValidationError, match="must carry a lap"):
        build(SAMPLES[EventType.LAP_COMPLETED], lap=None)


def test_payload_type_must_match_event_type() -> None:
    data = build(SAMPLES[EventType.HEARTBEAT]).model_dump()
    data["event_type"] = EventType.PIT_ENTRY
    with pytest.raises(ValidationError):
        EventEnvelope.model_validate(data)


def test_other_schema_versions_rejected() -> None:
    data = build(SAMPLES[EventType.HEARTBEAT]).model_dump()
    data["schema_version"] = EVENT_SCHEMA_VERSION + 1
    with pytest.raises(ValidationError, match="no upcaster"):
        EventEnvelope.model_validate(data)


def test_envelope_is_immutable() -> None:
    event = build(SAMPLES[EventType.HEARTBEAT])
    with pytest.raises(ValidationError):
        event.mode = EventMode.LIVE  # type: ignore[misc]


def test_none_without_reason_rejected() -> None:
    with pytest.raises(ValidationError, match="without a reason"):
        p.PitExit(pit_lane_duration_ms=None, stationary_duration_ms=2_400)


def test_value_and_reason_together_rejected() -> None:
    with pytest.raises(ValidationError, match="also marked unknown"):
        p.PitExit(
            pit_lane_duration_ms=21_000,
            stationary_duration_ms=2_400,
            unknown_reasons={"pit_lane_duration_ms": UnknownReason.NOT_OBSERVABLE},
        )


def test_reason_for_nonexistent_field_rejected() -> None:
    with pytest.raises(ValidationError, match="not a payload field"):
        p.Heartbeat(unknown_reasons={"bogus": UnknownReason.NOT_OBSERVABLE})


def test_not_applicable_fields_may_be_none() -> None:
    message = p.RaceControlMessage(category="Other", message="DRS ENABLED")
    assert message.sector is None


def test_time_penalty_needs_seconds_or_reason() -> None:
    with pytest.raises(ValidationError, match="time penalty"):
        p.PenaltyIssued(penalty_type=PenaltyType.TIME, reason="x", source_message="x")
    p.PenaltyIssued(penalty_type=PenaltyType.DRIVE_THROUGH, reason="x", source_message="x")


def test_lap_time_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        p.SectorCompleted(sector=1, sector_time_ms=0)


def test_payload_base_is_abstract_in_practice() -> None:
    with pytest.raises(TypeError, match="not a registered payload"):
        build(Payload())
