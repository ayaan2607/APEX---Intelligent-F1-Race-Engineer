"""Jolpica timing translation: durations, local pit times, classification codes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from apex.domain.timezones import parse_timezones
from apex.sources.jolpica.client import merge_split_laps
from apex.sources.jolpica.schemas import JPitStop, JResult
from apex.sources.jolpica.timing import (
    classification_flags,
    parse_duration,
    pit_time_utc,
    to_pit_stop,
    to_race_result,
)

ROOT = Path(__file__).resolve().parents[4]
LONDON = ZoneInfo("Europe/London")
LAS_VEGAS = ZoneInfo("America/Los_Angeles")


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("33.012", 33.012),
        ("1:26.067", 86.067),
        ("23:56.402", 1436.402),
        ("1:31:12.345", 5472.345),
        ("9", 9.0),
    ],
)
def test_parse_duration(text: str, seconds: float) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "1:2:3:4", "abc", "1:75.0x", "-1.0"])
def test_parse_duration_rejects_other_text(text: str) -> None:
    with pytest.raises(ValueError, match="unrecognised duration"):
        parse_duration(text)


def test_pit_time_uses_local_offset_including_daylight_saving() -> None:
    winter = datetime(2024, 3, 2, 15, tzinfo=UTC)  # GMT
    summer = datetime(2024, 7, 7, 14, tzinfo=UTC)  # BST
    assert pit_time_utc("15:20:00", winter, LONDON) == (
        datetime(2024, 3, 2, 15, 20, tzinfo=UTC),
        False,
    )
    assert pit_time_utc("15:20:00", summer, LONDON) == (
        datetime(2024, 7, 7, 14, 20, tzinfo=UTC),
        False,
    )


def test_pit_time_after_local_midnight_moves_to_next_day() -> None:
    # Las Vegas 2024: race starts 22:00 local (06:00 UTC next day).
    start = datetime(2024, 11, 24, 6, tzinfo=UTC)
    assert pit_time_utc("22:10:35", start, LAS_VEGAS) == (
        datetime(2024, 11, 24, 6, 10, 35, tzinfo=UTC),
        False,
    )
    assert pit_time_utc("00:30:00", start, LAS_VEGAS) == (
        datetime(2024, 11, 24, 8, 30, tzinfo=UTC),
        True,
    )


def test_pit_time_outside_race_window_is_rejected() -> None:
    start = datetime(2024, 3, 2, 15, tzinfo=UTC)
    with pytest.raises(ValueError, match="outside the race window"):
        pit_time_utc("22:00:01", start, LONDON)
    with pytest.raises(ValueError, match="unrecognised time of day"):
        pit_time_utc("3pm", start, LONDON)


def test_long_and_after_midnight_stops_are_reported() -> None:
    record = JPitStop.model_validate(
        {"driverId": "x", "lap": "30", "stop": "2", "time": "00:05:00", "duration": "24:01.5"}
    )
    translated = to_pit_stop(
        "2024-22-R", "x", record, datetime(2024, 11, 24, 6, tzinfo=UTC), LAS_VEGAS
    )
    assert translated.value.lane_s == 1441.5
    assert translated.value.time_local_raw == "00:05:00"
    assert sorted(i.rule for i in translated.issues) == [
        "long_pit_stop",
        "pit_time_after_midnight",
    ]


@pytest.mark.parametrize(
    ("code", "flags"),
    [
        ("1", (False, False, False)),
        ("R", (True, False, False)),
        ("D", (None, None, True)),
        ("E", (None, None, True)),
        ("W", (None, True, False)),
        ("N", (None, None, None)),
        ("F", (None, None, None)),
        ("?", (None, None, None)),
    ],
)
def test_classification_flags(code: str, flags: tuple[bool | None, ...]) -> None:
    assert classification_flags(code) == flags


def _result(**fields: object) -> JResult:
    base = {
        "number": "4",
        "position": "12",
        "positionText": "12",
        "Driver": {"driverId": "d", "givenName": "A", "familyName": "B"},
        "Constructor": {"constructorId": "c", "name": "C"},
        "laps": "56",
        "status": "+2 Laps",
    }
    return JResult.model_validate({**base, **fields})


def test_lapped_driver_has_laps_behind_and_raw_status() -> None:
    result = to_race_result("2019-01-R", "d", _result()).value
    assert (result.position, result.laps_behind, result.gap_to_leader_s) == (12, 2, None)
    assert result.gap_to_leader_raw == '"+2 Laps"'
    assert (result.dnf, result.status_raw) == (False, "+2 Laps")


def test_unknown_position_code_is_reported_and_position_not_stored() -> None:
    translated = to_race_result("2019-01-R", "d", _result(positionText="Z", status="?"))
    assert translated.value.position is None
    assert translated.value.position_text == "Z"
    assert [i.rule for i in translated.issues] == ["unknown_position_text"]


def test_numeric_position_with_disqualified_status_is_a_reported_dsq() -> None:
    translated = to_race_result(
        "2024-14-R", "d", _result(position="20", positionText="20", status="Disqualified")
    )
    result = translated.value
    assert (result.position, result.dsq, result.dnf) == (None, True, None)
    assert (result.position_text, result.status_raw) == ("20", "Disqualified")
    assert [i.rule for i in translated.issues] == ["position_text_status_conflict"]


def test_laps_split_across_pages_are_merged() -> None:
    laps = [
        {"number": "1", "Timings": [{"driverId": "a"}, {"driverId": "b"}]},
        {"number": "2", "Timings": [{"driverId": "a"}]},
        {"number": "2", "Timings": [{"driverId": "b"}]},
    ]
    merged = merge_split_laps(laps)
    assert [(lap["number"], len(lap["Timings"])) for lap in merged] == [("1", 2), ("2", 2)]


def test_curated_time_zones_load_and_cite_a_source() -> None:
    zones = parse_timezones(
        (ROOT / "config/reference/circuit_timezones.toml").read_text(encoding="utf-8")
    )
    assert zones.zone("vegas") == LAS_VEGAS
    assert zones.zone("not_a_circuit") is None
    assert zones.sources


def test_unknown_zone_or_missing_source_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown time zone"):
        parse_timezones('[sources]\na = "https://x.test"\n[circuits]\nx = "Mars/Olympus"\n')
    with pytest.raises(ValidationError, match="cite a source"):
        parse_timezones('[circuits]\nx = "Europe/London"\n')
