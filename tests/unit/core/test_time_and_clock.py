from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ValidationError

from apex.core.clock import ManualClock, SystemClock
from apex.core.time import UtcDatetime, ensure_utc, format_utc

START = datetime(2024, 9, 1, 13, 0, tzinfo=UTC)


class _Model(BaseModel):
    at: UtcDatetime


def test_ensure_utc_converts_offset() -> None:
    local = datetime(2024, 9, 1, 15, 0, tzinfo=timezone(timedelta(hours=2)))
    assert ensure_utc(local) == START
    assert ensure_utc(local).tzinfo is UTC


def test_ensure_utc_rejects_naive() -> None:
    with pytest.raises(ValueError, match="naive"):
        ensure_utc(datetime(2024, 1, 1))  # noqa: DTZ001


def test_format_utc_is_canonical() -> None:
    assert format_utc(START) == "2024-09-01T13:00:00.000000Z"


def test_utc_datetime_field_rejects_naive_string() -> None:
    with pytest.raises(ValidationError):
        _Model.model_validate({"at": "2024-09-01T13:00:00"})


def test_utc_datetime_field_normalises() -> None:
    assert _Model.model_validate({"at": "2024-09-01T15:00:00+02:00"}).at == START


def test_system_clock_is_utc() -> None:
    assert SystemClock().now().tzinfo is UTC


def test_manual_clock_moves_forward_only() -> None:
    clock = ManualClock(START)
    clock.advance(timedelta(seconds=5))
    assert clock.now() == START + timedelta(seconds=5)
    clock.set(START + timedelta(minutes=1))
    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(seconds=-1))
    with pytest.raises(ValueError, match="backwards"):
        clock.set(START)


def test_manual_clock_rejects_naive_start() -> None:
    with pytest.raises(ValueError, match="naive"):
        ManualClock(datetime(2024, 1, 1))  # noqa: DTZ001
