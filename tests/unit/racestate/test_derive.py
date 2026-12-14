"""Derivation rules: track status, session phase, running order, tyre age."""

from datetime import UTC, datetime, timedelta

import pytest

from apex.domain.enums import SessionPhase, TrackStatus
from apex.racestate.derive import (
    milliseconds_between,
    running_order,
    session_phase_after,
    track_status_after,
    tyre_age,
)

T = datetime(2024, 3, 2, 15, tzinfo=UTC)


@pytest.mark.parametrize(
    ("current", "category", "flag", "scope", "message", "expected"),
    [
        (
            TrackStatus.GREEN,
            "SafetyCar",
            None,
            None,
            "VIRTUAL SAFETY CAR DEPLOYED",
            TrackStatus.VSC,
        ),
        (
            TrackStatus.VSC,
            "SafetyCar",
            None,
            None,
            "VIRTUAL SAFETY CAR ENDING",
            TrackStatus.VSC_ENDING,
        ),
        (TrackStatus.VSC, "SafetyCar", None, None, "SAFETY CAR DEPLOYED", TrackStatus.SAFETY_CAR),
        (TrackStatus.GREEN, "Flag", "RED", "Track", "RED FLAG", TrackStatus.RED),
        (TrackStatus.SAFETY_CAR, "Flag", "CLEAR", "Track", "TRACK CLEAR", TrackStatus.GREEN),
        (TrackStatus.VSC_ENDING, "Flag", "CLEAR", "Track", "TRACK CLEAR", TrackStatus.GREEN),
        (TrackStatus.RED, "Flag", "CLEAR", "Track", "TRACK CLEAR", None),
        (TrackStatus.RED, "SessionStatus", None, None, "SESSION STARTED", TrackStatus.GREEN),
        (None, "SessionStatus", None, None, "SESSION STARTED", TrackStatus.GREEN),
        (TrackStatus.SAFETY_CAR, "SafetyCar", None, None, "SAFETY CAR IN THIS LAP", None),
        (TrackStatus.GREEN, "Flag", "GREEN", "Track", "GREEN LIGHT - PIT EXIT OPEN", None),
        (
            TrackStatus.GREEN,
            "Flag",
            "DOUBLE YELLOW",
            "Sector",
            "DOUBLE YELLOW IN TRACK SECTOR 4",
            None,
        ),
        (TrackStatus.GREEN, "Flag", "CLEAR", "Sector", "CLEAR IN TRACK SECTOR 4", None),
        (
            TrackStatus.GREEN,
            "Other",
            None,
            None,
            "FIA STEWARDS: 5 SECOND TIME PENALTY FOR CAR 63 (RUS) - SAFETY CAR INFRINGEMENT",
            None,
        ),
    ],
)
def test_track_status_rules(
    current: TrackStatus | None,
    category: str,
    flag: str | None,
    scope: str | None,
    message: str,
    expected: TrackStatus | None,
) -> None:
    result = track_status_after(
        current, category=category, flag=flag, scope=scope, message=message
    )
    assert result == expected


def test_session_phase_comes_only_from_session_status_messages() -> None:
    assert (
        session_phase_after(category="SessionStatus", message="SESSION STARTED")
        is SessionPhase.STARTED
    )
    assert (
        session_phase_after(category="SessionStatus", message="SESSION ABORTED")
        is SessionPhase.ABORTED
    )
    assert (
        session_phase_after(category="SessionStatus", message="SESSION FINISHED")
        is SessionPhase.FINISHED
    )
    assert session_phase_after(category="Flag", message="SESSION STARTED") is None
    assert session_phase_after(category="SessionStatus", message="SESSION RESUMED") is None


def test_running_order_by_laps_then_crossing_time_then_driver() -> None:
    order = running_order(
        {
            "c": (3, T + timedelta(seconds=5)),
            "a": (4, T + timedelta(seconds=9)),
            "b": (4, T + timedelta(seconds=2)),
            "d": (3, T + timedelta(seconds=5)),
            "e": (0, None),
        }
    )
    assert order == ["b", "a", "c", "d"]


def test_milliseconds_and_tyre_age() -> None:
    assert milliseconds_between(T, T + timedelta(microseconds=1_234_500)) == 1234
    assert milliseconds_between(T + timedelta(seconds=1), T) == -1000
    assert tyre_age(3, stint_start_lap=10, laps_completed=9) == 3
    assert tyre_age(3, stint_start_lap=10, laps_completed=12) == 6
    assert tyre_age(0, stint_start_lap=1, laps_completed=0) == 0
