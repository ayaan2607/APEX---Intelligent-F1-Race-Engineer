"""Session matching and driver resolution (pure functions)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from apex.domain.enums import SessionType
from apex.ingestion.openf1_timing import (
    ApexSession,
    ReferenceView,
    match_sessions,
    resolve_drivers,
)
from apex.sources.openf1.schemas import ODriver, OSession

START = datetime(2024, 3, 2, 15, tzinfo=UTC)


def osession(key: int, name: str, start: datetime, meeting: int = 1) -> OSession:
    return OSession(
        session_key=key, meeting_key=meeting, session_name=name, date_start=start, year=2024
    )


def apex(session_id: str, kind: SessionType, start: datetime | None, day: date) -> ApexSession:
    return ApexSession(session_id, session_id[:7], kind, "unconfirmed", day, start)


def test_match_by_type_and_start_time() -> None:
    schedule = [
        apex("2024-01-R", SessionType.R, START, START.date()),
        apex("2024-02-R", SessionType.R, START + timedelta(days=7), START.date()),
    ]
    matches, issues = match_sessions([osession(1, "Race", START + timedelta(hours=1))], schedule)
    assert matches[1].session_id == "2024-01-R"
    assert issues == []


def test_match_by_date_when_apex_has_no_time() -> None:
    schedule = [apex("2021-02-FP1", SessionType.FP1, None, START.date())]
    matches, _ = match_sessions([osession(1, "Practice 1", START)], schedule)
    assert matches[1].session_id == "2021-02-FP1"


def test_unmatched_and_testing_sessions_are_reported() -> None:
    schedule = [apex("2024-01-R", SessionType.R, START, START.date())]
    sessions = [
        osession(1, "Race", START + timedelta(days=3)),
        osession(2, "Day 1", START - timedelta(days=9)),
    ]
    matches, issues = match_sessions(sessions, schedule)
    assert matches == {}
    assert {(i.rule, i.severity.value) for i in issues} == {
        ("unmatched_session", "error"),
        ("not_championship_session", "info"),
    }


def test_two_openf1_sessions_cannot_share_one_apex_session() -> None:
    schedule = [apex("2024-01-R", SessionType.R, START, START.date())]
    sessions = [osession(1, "Race", START), osession(2, "Race", START + timedelta(minutes=5))]
    matches, issues = match_sessions(sessions, schedule)
    assert list(matches) == [1]
    assert [i.rule for i in issues] == ["duplicate_session_match"]


def test_postponed_session_matches_within_its_event() -> None:
    # Qualifying moved from Saturday afternoon to Sunday morning (rain).
    schedule = [
        apex("2024-21-Q", SessionType.Q, START - timedelta(days=1), START.date()),
        apex("2024-21-R", SessionType.R, START, START.date()),
    ]
    sessions = [
        osession(1, "Qualifying", START - timedelta(hours=6), meeting=9),
        osession(2, "Race", START, meeting=9),
    ]
    matches, issues = match_sessions(sessions, schedule)
    assert {k: m.session_id for k, m in matches.items()} == {1: "2024-21-Q", 2: "2024-21-R"}
    assert issues == []


def test_weekend_shifted_by_a_day_matches_its_event() -> None:
    # One source lists every session a day early.
    schedule = [
        apex("2024-22-FP1", SessionType.FP1, START - timedelta(days=3), START.date()),
        apex("2024-22-R", SessionType.R, START - timedelta(days=1), START.date()),
    ]
    sessions = [
        osession(1, "Practice 1", START - timedelta(days=2), meeting=9),
        osession(2, "Race", START, meeting=9),
    ]
    matches, _ = match_sessions(sessions, schedule)
    assert {k: m.session_id for k, m in matches.items()} == {1: "2024-22-FP1", 2: "2024-22-R"}


def odriver(car: int, code: str, first: str, last: str, team: str) -> ODriver:
    return ODriver(session_key=1, driver_number=car, name_acronym=code, first_name=first,
                   last_name=last, full_name=f"{first} {last}", team_name=team)  # fmt: skip


SESSION = apex("2024-01-FP1", SessionType.FP1, START, START.date())


def view(**overrides: object) -> ReferenceView:
    base: dict[str, object] = {
        "session_entries": {},
        "event_entries": {7: {("ada", "bulls")}},
        "driver_codes": {"ada": "TES", "bo": "BOR"},
        "drivers_by_code_and_name": {("BOR", "borg"): ["bo"]},
        "season_teams": {"bo": "bulls"},
    }
    return ReferenceView(**{**base, **overrides})  # type: ignore[arg-type]


def test_resolution_order_and_new_driver() -> None:
    drivers = [
        odriver(40, "ROO", "Dee", "Rookie", "Bulls Racing"),
        odriver(7, "TES", "Ada", "Testa", "Bulls Racing"),
        odriver(12, "BOR", "Bo", "Borg", "Bulls Racing"),
    ]
    out = resolve_drivers(SESSION, drivers, view())
    assert out.drivers == {7: "ada", 12: "bo", 40: "dee_rookie"}
    assert {e["driver_id"]: e["team_id"] for e in out.new_entries} == {
        "ada": "bulls", "bo": "bulls", "dee_rookie": "bulls"
    }  # fmt: skip
    assert [d["driver_id"] for d in out.new_drivers] == ["dee_rookie"]
    assert [i.rule for i in out.issues] == ["driver_created"]


def test_code_mismatch_blocks_resolution() -> None:
    out = resolve_drivers(SESSION, [odriver(7, "XXX", "Ada", "Testa", "Bulls")], view())
    assert out.drivers == {}
    assert [i.rule for i in out.issues] == ["driver_code_mismatch"]


def test_new_driver_needs_a_team() -> None:
    out = resolve_drivers(SESSION, [odriver(40, "ROO", "Dee", "Rookie", "Nobody")], view())
    assert out.drivers == {}
    assert [i.rule for i in out.issues] == ["unresolved_team"]


def test_new_driver_cannot_take_an_existing_id() -> None:
    reference = view(driver_codes={"ada": "TES", "dee_rookie": "DRK"})
    drivers = [
        odriver(7, "TES", "Ada", "Testa", "Bulls"),
        odriver(40, "ROO", "Dee", "Rookie", "Bulls"),
    ]
    out = resolve_drivers(SESSION, drivers, reference)
    assert 40 not in out.drivers
    assert "driver_id_collision" in [i.rule for i in out.issues]


def test_existing_driver_without_code_is_matched_by_name() -> None:
    reference = view(driver_codes={"ada": "TES", "felipe_drugovich": None})
    drivers = [
        odriver(7, "TES", "Ada", "Testa", "Bulls"),
        odriver(34, "DRU", "Felipe", "Drugovich", "Bulls"),
    ]
    out = resolve_drivers(SESSION, drivers, reference)
    assert out.drivers[34] == "felipe_drugovich"
    assert out.new_drivers == []
    assert out.issues == []
