"""OpenF1 response parsing and translation."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from apex.domain.enums import NominalCompound, SessionType
from apex.sources.http import RawResponse
from apex.sources.openf1.client import OpenF1Client, OpenF1Error, parse_records
from apex.sources.openf1.schemas import OSessionResult, OStint
from apex.sources.openf1.translate import parse_gap, session_type_for, to_result, to_stint

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def response(status: int, body: object) -> RawResponse:
    return RawResponse("https://openf1.test/v1/laps", status, json.dumps(body).encode(), NOW)


def test_no_results_404_is_an_empty_list() -> None:
    assert parse_records(response(404, {"detail": "No results found."})) == []


@pytest.mark.parametrize(
    ("status", "body"), [(404, {"detail": "Not Found"}), (200, {"a": 1}), (200, [1, 2])]
)
def test_unexpected_bodies_fail(status: int, body: object) -> None:
    with pytest.raises(OpenF1Error):
        parse_records(response(status, body))


def test_client_sends_sorted_string_params() -> None:
    seen: list[tuple[str, dict[str, str]]] = []

    def fetch(path: str, params: dict[str, str]) -> RawResponse:
        seen.append((path, params))
        return response(200, [{"x": 1}])

    records = OpenF1Client(fetch).records("laps", session_key=9472, driver_number=1)
    assert records.items == [{"x": 1}]
    assert seen == [("laps", {"driver_number": "1", "session_key": "9472"})]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Practice 1", SessionType.FP1),
        ("Sprint Shootout", SessionType.SQ),
        ("Sprint Qualifying", SessionType.SQ),
        ("Race", SessionType.R),
        ("Day 1", None),
    ],
)
def test_session_names(name: str, expected: SessionType | None) -> None:
    assert session_type_for(name) is expected


@pytest.mark.parametrize(
    ("gap", "expected"),
    [
        (None, (None, None, True)),
        (0, (0.0, None, True)),
        (1.5, (1.5, None, True)),
        ("+1 LAP", (None, 1, True)),
        ("+3 LAPS", (None, 3, True)),
        ("DNF", (None, None, False)),
    ],
)
def test_parse_gap(gap: float | str | None, expected: tuple[object, ...]) -> None:
    assert parse_gap(gap) == expected


def test_qualifying_result_uses_phase_columns() -> None:
    record = OSessionResult.model_validate(
        {
            "session_key": 1,
            "driver_number": 1,
            "position": 1,
            "duration": [90.0, 89.5, None],
            "gap_to_leader": [0.0, 0.1, None],
        }
    )
    result = to_result(record, "2024-01-Q", "ada").value
    assert (result.q1_s, result.q2_s, result.q3_s, result.duration_s) == (90.0, 89.5, None, None)
    assert result.gap_to_leader_raw == "[0.0, 0.1, null]"
    assert result.gap_to_leader_s is None


def test_unparsable_gap_is_kept_raw_and_reported() -> None:
    record = OSessionResult.model_validate(
        {"session_key": 1, "driver_number": 1, "duration": 5000.0, "gap_to_leader": "DNF"}
    )
    translated = to_result(record, "2024-01-R", "ada")
    assert translated.value.gap_to_leader_raw == '"DNF"'
    assert translated.value.gap_to_leader_s is None
    assert [i.rule for i in translated.issues] == ["unparsable_gap"]


def test_unknown_compound_is_kept_raw() -> None:
    stint = OStint.model_validate(
        {"session_key": 1, "driver_number": 1, "stint_number": 1, "compound": "TEST_UNKNOWN"}
    )
    translated = to_stint(stint, "2024-01-FP1", "ada")
    assert translated.value.compound_raw == "TEST_UNKNOWN"
    assert translated.value.compound is None
    assert [i.rule for i in translated.issues] == ["unknown_compound"]
    known = OStint.model_validate(
        {"session_key": 1, "driver_number": 1, "stint_number": 1, "compound": "INTERMEDIATE"}
    )
    assert to_stint(known, "2024-01-FP1", "ada").value.compound is NominalCompound.INTERMEDIATE


def test_empty_stint_is_stored_as_given() -> None:
    stint = OStint.model_validate(
        {"session_key": 1, "driver_number": 1, "stint_number": 1, "compound": "HARD",
         "lap_start": 1, "lap_end": 0, "tyre_age_at_start": 0}
    )  # fmt: skip
    translated = to_stint(stint, "2024-01-FP1", "ada")
    assert (translated.value.lap_start, translated.value.lap_end) == (1, 0)
    assert translated.value.is_empty
    assert [i.rule for i in translated.issues] == ["empty_stint"]
    backwards = OStint.model_validate(
        {"session_key": 1, "driver_number": 1, "stint_number": 1, "lap_start": 5, "lap_end": 3}
    )
    with pytest.raises(ValueError, match="empty stint"):
        to_stint(backwards, "2024-01-FP1", "ada")
