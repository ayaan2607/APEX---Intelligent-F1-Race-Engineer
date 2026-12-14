"""Translation from Jolpica records to domain models."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest

from apex.domain.enums import EventFormat, SessionLifecycle, SessionType
from apex.domain.quality import Severity
from apex.sources.jolpica.schemas import JDriver, JRace
from apex.sources.jolpica.translate import (
    infer_format,
    lifecycle_for,
    parse_utc_time,
    to_circuit,
    to_driver,
    to_event,
    to_sessions,
    to_slug,
)
from tests.fakes.jolpica import DRIVERS, at, circuit, race

NOW = datetime(2024, 6, 1, tzinfo=UTC)


def jrace(**sessions: Any) -> JRace:
    return JRace.model_validate(race(2023, 4, circuit("baku", "Baku"), "2023-04-30", **sessions))


def test_parse_utc_time() -> None:
    assert parse_utc_time(date(2024, 3, 2), "15:00:00Z") == datetime(2024, 3, 2, 15, tzinfo=UTC)
    assert parse_utc_time(date(2024, 3, 2), None) is None
    with pytest.raises(ValueError, match="HH:MM:SSZ"):
        parse_utc_time(date(2024, 3, 2), "15:00")


@pytest.mark.parametrize(
    ("sessions", "expected"),
    [
        ({"FirstPractice": at("2023-04-28")}, EventFormat.CONVENTIONAL),
        ({"Sprint": at("2023-04-29")}, EventFormat.SPRINT_2021),
        ({"Sprint": at("2023-04-29"), "SprintShootout": at("2023-04-29")},
         EventFormat.SPRINT_SHOOTOUT),
        ({"Sprint": at("2023-04-29"), "SprintQualifying": at("2023-04-28")},
         EventFormat.SPRINT_QUALIFYING),
    ],
)  # fmt: skip
def test_infer_format(sessions: dict[str, Any], expected: EventFormat) -> None:
    assert infer_format(jrace(**sessions)) is expected


def test_shootout_and_sprint_qualifying_both_map_to_sq() -> None:
    for key in ("SprintShootout", "SprintQualifying"):
        result = to_sessions(jrace(**{key: at("2023-04-29"), "Sprint": at("2023-04-29")}),
                             set(), NOW)  # fmt: skip
        types = {s.session_type for s in result.value}
        assert types == {SessionType.R, SessionType.S, SessionType.SQ}


def test_date_only_sessions_keep_date_and_unknown_time() -> None:
    result = to_sessions(jrace(time=None, FirstPractice=at("2023-04-28", None)), set(), NOW)
    fp1 = next(s for s in result.value if s.session_type is SessionType.FP1)
    assert fp1.scheduled_date == date(2023, 4, 28)
    assert fp1.start_utc is None
    assert result.issues == []


def test_unparsable_session_time_is_reported_not_guessed() -> None:
    result = to_sessions(jrace(FirstPractice=at("2023-04-28", "noon")), set(), NOW)
    fp1 = next(s for s in result.value if s.session_type is SessionType.FP1)
    assert fp1.start_utc is None
    assert [i.rule for i in result.issues] == ["unparsable_time"]


def test_lifecycle_needs_evidence_for_completed() -> None:
    past, future = date(2024, 5, 1), date(2024, 7, 1)
    assert lifecycle_for(SessionType.R, past, None, {SessionType.R}, NOW) is (
        SessionLifecycle.COMPLETED
    )
    assert lifecycle_for(SessionType.FP1, past, None, set(), NOW) is SessionLifecycle.UNCONFIRMED
    assert lifecycle_for(SessionType.R, future, None, set(), NOW) is SessionLifecycle.SCHEDULED
    later_today = datetime(2024, 6, 1, 18, tzinfo=UTC)
    assert lifecycle_for(SessionType.Q, NOW.date(), later_today, set(), NOW) is (
        SessionLifecycle.SCHEDULED
    )


def test_event_and_circuit_translation() -> None:
    race_model = jrace()
    event = to_event(race_model, "baku").value
    assert event.event_id == "2023-04"
    assert event.race_start_utc == datetime(2023, 4, 30, 13, tzinfo=UTC)
    translated = to_circuit(race_model.circuit).value
    assert translated.timezone is None
    assert translated.latitude == 10.5


def test_invalid_slug_is_slugified_with_issue() -> None:
    result = to_slug("De-Vries", "driver")
    assert result.value == "de_vries"
    assert result.issues[0].rule == "id_slugified"
    assert result.issues[0].entity_key == {"jolpica_id": "De-Vries"}
    assert to_slug("max_verstappen", "driver").issues == []


def test_driver_invalid_optional_values_become_unknown_with_issues() -> None:
    record = {**DRIVERS[0], "code": "te", "permanentNumber": "0"}
    result = to_driver(JDriver.model_validate(record))
    assert result.value.code is None
    assert result.value.permanent_number is None
    assert {i.rule for i in result.issues} == {"invalid_driver_code", "invalid_permanent_number"}
    assert all(i.severity is Severity.WARNING for i in result.issues)


def test_driver_without_code_is_valid() -> None:
    record = {k: v for k, v in DRIVERS[0].items() if k not in {"code", "permanentNumber"}}
    result = to_driver(JDriver.model_validate(record))
    assert result.value.code is None
    assert result.issues == []
