"""Telemetry windows, request paths and response validation."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apex.domain.enums import TelemetryKind
from apex.sources.http import RawResponse
from apex.sources.openf1.telemetry import (
    LEAD,
    TRAIL,
    WINDOW,
    Window,
    parse_window,
    plan_windows,
    request_path,
)

START = datetime(2024, 3, 2, 15, 0, tzinfo=UTC)
WINDOW_1530 = Window(START + timedelta(minutes=30), START + timedelta(minutes=35))
PARAMS = WINDOW_1530.params(9472)


def _response(body: Any, status: int = 200) -> RawResponse:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return RawResponse(url="car_data", status=status, content=content, fetched_at=START)


def _row(**fields: Any) -> dict[str, Any]:
    base = {
        "date": "2024-03-02T15:30:00.153000+00:00",
        "session_key": 9472,
        "driver_number": 1,
        "speed": 119,
        "rpm": 7304,
        "n_gear": 4,
        "throttle": 9,
        "brake": 0,
        "drs": 0,
    }
    return {**base, **fields}


def test_windows_cover_the_session_with_lead_and_trail_and_are_aligned() -> None:
    end = START + timedelta(minutes=97)
    windows = plan_windows(START + timedelta(seconds=7), end)

    assert windows[0].start == START - LEAD
    assert windows[-1].end >= end + TRAIL > windows[-1].start
    assert all(b.start == a.end for a, b in itertools.pairwise(windows))
    assert all(w.end - w.start == WINDOW for w in windows)
    assert plan_windows(START + timedelta(seconds=7), end) == windows  # deterministic


def test_window_ending_before_start_is_rejected() -> None:
    with pytest.raises(ValueError, match="before it starts"):
        plan_windows(START, START - timedelta(minutes=1))


def test_request_path_uses_literal_comparison_operators() -> None:
    path, params = request_path("car_data", PARAMS)

    assert path == ("car_data?session_key=9472&date>=2024-03-02T15:30:00&date<2024-03-02T15:35:00")
    assert params == {}
    assert request_path("sessions", {"year": "2024"}) == ("sessions", {"year": "2024"})


def test_valid_window_is_parsed_with_values_unchanged() -> None:
    frame = parse_window(TelemetryKind.CAR_DATA, PARAMS, _response([_row(), _row(drs=14)]))

    assert frame.height == 2
    assert frame.columns == [
        "driver_number",
        "date",
        "speed",
        "rpm",
        "n_gear",
        "throttle",
        "brake",
        "drs",
    ]
    assert frame["drs"].to_list() == [0, 14]
    assert str(frame.schema["date"]) == "Datetime(time_unit='us', time_zone='UTC')"


def test_no_results_404_is_an_empty_window() -> None:
    response = _response({"detail": "No results found."}, status=404)

    assert parse_window(TelemetryKind.LOCATION, PARAMS, response).height == 0


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (json.dumps([_row()]).encode()[:-20], "not complete JSON"),
        ({"detail": "oops"}, "list of objects"),
        ([_row(session_key=1)], "session_key"),
        ([_row(date="2024-03-02T15:35:00+00:00")], "outside the window"),
        ([_row(date="2024-03-02T15:29:59.999+00:00")], "outside the window"),
        ([_row(date="2024-03-02T15:31:00")], "no UTC offset"),
        ([_row(speed=12.5)], "not an integer"),
        ([_row(driver_number=None)], "driver_number missing"),
    ],
)
def test_inconsistent_window_is_rejected(body: Any, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_window(TelemetryKind.CAR_DATA, PARAMS, _response(body))


def test_missing_value_is_kept_as_null_not_invented() -> None:
    frame = parse_window(TelemetryKind.CAR_DATA, PARAMS, _response([_row(rpm=None)]))

    assert frame["rpm"].to_list() == [None]
