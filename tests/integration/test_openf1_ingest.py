"""End-to-end OpenF1 timing ingestion against fake servers and a scratch database."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select, text

from apex.core.rate_limit import RateLimit, RateLimiter
from apex.ingestion.openf1_timing import (
    IngestSummary,
    OpenF1IngestConfig,
    ingest_openf1_timing,
)
from apex.ingestion.timing_quality import format_report, timing_quality
from apex.sources.http import PoliteHttpClient, RetryPolicy
from apex.storage import schema
from tests.fakes.openf1 import BASE_URL, FakeOpenF1
from tests.integration.test_jolpica_ingest import Harness as JolpicaHarness
from tests.unit.core.test_rate_limit import FakeSleeper

pytestmark = pytest.mark.integration

AFTER_SEASON = datetime(2024, 8, 1, tzinfo=UTC)
TIMING_TABLES = [
    schema.session_result,
    schema.starting_grid,
    schema.lap,
    schema.stint,
    schema.pit_stop,
    schema.weather_sample,
    schema.race_control_message,
]


def _truncate_all(engine: Engine) -> None:
    names = ", ".join(t.fullname for t in schema.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {names} CASCADE"))


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


class Harness:
    """Loads fake Jolpica reference data, then runs the OpenF1 pipeline."""

    def __init__(self, engine: Engine, raw_root: Path) -> None:
        self.engine = engine
        self.reference = JolpicaHarness(engine, raw_root)
        self.reference.clock.set(AFTER_SEASON)
        self.reference.run(seasons=(2024,))
        self.clock = self.reference.clock
        self.raw_root = raw_root
        self.fake = FakeOpenF1()

    def run(self, refresh: bool = False, event_ids: frozenset[str] | None = None) -> IngestSummary:
        limiter = RateLimiter(
            [RateLimit(3, timedelta(seconds=1)), RateLimit(30, timedelta(minutes=1))],
            self.clock,
            FakeSleeper(self.clock),
        )
        http = PoliteHttpClient(
            base_url=BASE_URL,
            user_agent="APEX-Test/1.0",
            limiter=limiter,
            clock=self.clock,
            retry=RetryPolicy(max_attempts=2),
            transport=self.fake.transport(),
        )
        try:
            return ingest_openf1_timing(
                engine=self.engine,
                http=http,
                raw_root=self.raw_root,
                config=OpenF1IngestConfig(seasons=(2024,), refresh=refresh, event_ids=event_ids),
                clock=self.clock,
            )
        finally:
            http.close()

    def count(self, table: Any, **where: Any) -> int:
        query = select(func.count()).select_from(table)
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with self.engine.connect() as connection:
            return int(connection.execute(query).scalar_one())

    def rows(self, table: Any, **where: Any) -> Sequence[Any]:
        query = select(table)
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with self.engine.connect() as connection:
            return connection.execute(query).mappings().all()

    def issues(self, run_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows(schema.data_quality_issue, run_id=run_id)]


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    return Harness(engine, tmp_path / "raw")


def test_full_load_with_provenance_and_confirmed_sessions(harness: Harness) -> None:
    summary = harness.run()

    assert summary.status == "succeeded", harness.issues(summary.run_id)
    assert summary.stats["sessions_loaded"] == 10
    counts = {t.name: harness.count(t) for t in TIMING_TABLES}
    # Per round: FP1 of round 1 has 4 drivers, every other session 3. Laps: 2 per
    # driver, 3 in race-like sessions (car 33 lapped: 2) -> 34 laps per round.
    # Stints: 1 per driver, 2 in the 3 race-like sessions. Grid: 3 qualifying sessions.
    assert counts == {
        "session_result": 16 + 15,
        "starting_grid": 3 * 3,
        "lap": 34 + 34,
        "stint": 13 + 9 + 3 * 3 * 2,
        "pit_stop": 3 * 3,
        "weather_sample": 10 * 2,
        "race_control_message": 10 * 2,
    }
    with harness.engine.connect() as connection:
        for table in TIMING_TABLES:
            runs: Sequence[Any] = (
                connection.execute(select(table.c.ingestion_run_id).distinct()).scalars().all()
            )
            providers: Any = connection.execute(
                select(table.c.source_provider).distinct()
            ).scalars()
            assert [str(r) for r in runs] == [summary.run_id], table.name
            assert list(providers) == ["openf1"], table.name
        lifecycles: dict[str, str] = dict(
            connection.execute(
                select(schema.session.c.session_id, schema.session.c.lifecycle)
            ).all()
        )
        mapped: Sequence[str] = (
            connection.execute(
                select(schema.source_id_map.c.apex_id).where(
                    schema.source_id_map.c.provider == "openf1"
                )
            )
            .scalars()
            .all()
        )
    assert set(lifecycles.values()) == {"completed"}
    assert len(mapped) == 10


def test_practice_only_driver_is_created_and_reported(harness: Harness) -> None:
    summary = harness.run()
    driver = harness.rows(schema.driver, driver_id="dee_rookie")
    assert len(driver) == 1
    assert driver[0]["code"] == "ROO"
    assert driver[0]["source_provider"] == "openf1"
    entry = harness.rows(schema.session_entry, session_id="2024-01-FP1", driver_id="dee_rookie")
    assert entry[0]["team_id"] == "alphatauri"
    assert harness.count(schema.session_entry, session_id="2024-01-FP1") == 4
    created = [i for i in harness.issues(summary.run_id) if i["rule"] == "driver_created"]
    assert len(created) == 1
    assert created[0]["severity"] == "warning"


def test_testing_days_are_reported_not_loaded(harness: Harness) -> None:
    summary = harness.run()
    rules = [i for i in harness.issues(summary.run_id) if i["rule"] == "not_championship_session"]
    assert len(rules) == 1
    assert rules[0]["severity"] == "info"


def test_result_values_and_unknowns(harness: Harness) -> None:
    harness.run()
    race = {r["driver_id"]: r for r in harness.rows(schema.session_result, session_id="2024-01-R")}
    assert race["ada_testa"]["gap_to_leader_s"] == 0
    assert race["borg"]["gap_to_leader_s"] == pytest.approx(1.234)
    lapped = race["cy_example"]
    assert (lapped["gap_to_leader_s"], lapped["laps_behind"]) == (None, 1)
    assert lapped["gap_to_leader_raw"] == '"+1 LAP"'
    assert lapped["points"] == 15.0
    quali = {
        r["driver_id"]: r for r in harness.rows(schema.session_result, session_id="2024-01-Q")
    }
    assert (quali["borg"]["q1_s"], quali["borg"]["q3_s"]) == (90.1, 89.5)
    assert quali["cy_example"]["q2_s"] is None
    assert quali["cy_example"]["duration_s"] is None
    grid = harness.rows(schema.starting_grid, session_id="2024-01-Q")
    assert sorted(r["position"] for r in grid) == [1, 2, 3]
    pit = harness.rows(schema.pit_stop, session_id="2024-01-R", driver_id="ada_testa")[0]
    assert (pit["lane_s"], pit["stationary_s"]) == (22.5, None)
    stint = harness.rows(schema.stint, session_id="2024-01-R", driver_id="ada_testa")
    assert {(s["compound_raw"], s["compound"]) for s in stint} == {
        ("SOFT", "soft"),
        ("HARD", "hard"),
    }
    message = [
        m
        for m in harness.rows(schema.race_control_message, session_id="2024-01-R")
        if m["car_number"] == 7
    ]
    assert message[0]["driver_id"] == "ada_testa"


def test_second_run_makes_no_requests_and_no_changes(harness: Harness) -> None:
    harness.run()
    before = len(harness.fake.requests)
    summary = harness.run()
    assert summary.status == "succeeded"
    assert len(harness.fake.requests) == before
    assert summary.stats.get("http_requests", 0) == 0
    changed = {k: v for k, v in summary.stats.items() if k.endswith(("_inserted", "_updated"))}
    assert all(v == 0 for v in changed.values()), changed
    assert summary.stats["lap_unchanged"] == harness.count(schema.lap)


def test_unfinished_sessions_are_not_loaded(harness: Harness) -> None:
    recently = harness.clock.now() - timedelta(minutes=10)
    for session in harness.fake.sessions.values():
        session["session"]["date_end"] = recently.isoformat()
    summary = harness.run(event_ids=frozenset({"2024-02"}))
    assert summary.stats["sessions_not_finished"] == 5
    assert summary.stats.get("sessions_loaded", 0) == 0
    assert harness.count(schema.lap) == 0


def test_unresolvable_driver_records_are_reported_and_run_is_partial(harness: Harness) -> None:
    race = harness.fake.sessions[9105]
    race["drivers"].append(
        {
            "session_key": 9105,
            "driver_number": 99,
            "name_acronym": "UNK",
            "first_name": "Un",
            "last_name": "Known",
            "full_name": "Un KNOWN",
            "team_name": "Mystery Team",
        }
    )
    race["laps"].append({**race["laps"][0], "driver_number": 99})
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    assert summary.status == "partial"
    rules = {i["rule"] for i in harness.issues(summary.run_id) if i["severity"] == "error"}
    assert rules == {"unresolved_team", "records_without_driver"}
    assert harness.count(schema.driver, driver_id="un_known") == 0


def test_code_mismatch_is_not_resolved(harness: Harness) -> None:
    harness.fake.sessions[9105]["drivers"][0]["name_acronym"] = "XXX"
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    assert summary.status == "partial"
    errors = [i for i in harness.issues(summary.run_id) if i["severity"] == "error"]
    assert {i["rule"] for i in errors} == {"driver_code_mismatch", "records_without_driver"}
    assert harness.count(schema.lap, session_id="2024-01-R", driver_id="ada_testa") == 0


def test_invalid_record_is_reported_and_others_stored(harness: Harness) -> None:
    harness.fake.sessions[9105]["laps"][0]["lap_duration"] = -1.0
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    assert summary.status == "partial"
    errors = [i for i in harness.issues(summary.run_id) if i["severity"] == "error"]
    assert [i["rule"] for i in errors] == ["invalid_record"]
    assert harness.count(schema.lap, session_id="2024-01-R") == 3 + 3 + 2 - 1


def test_messages_before_the_race_are_stored_without_a_lap(harness: Harness) -> None:
    """OpenF1 numbers them lap 0 since 2026 (no lap before that)."""
    messages = harness.fake.sessions[9105]["race_control"]
    messages[0]["lap_number"] = 0
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    assert summary.status == "succeeded"
    stored = harness.rows(schema.race_control_message, session_id="2024-01-R")
    assert len(stored) == len(messages)
    assert [m["lap_number"] for m in stored if m["message"] == messages[0]["message"]] == [None]
    rules = [i["rule"] for i in harness.issues(summary.run_id)]
    assert rules.count("message_before_lap_one") == 1


def test_an_unknown_safety_car_wording_is_reported(harness: Harness) -> None:
    """In 2026 race control shortened VIRTUAL SAFETY CAR to VSC; the next change must show."""
    messages = harness.fake.sessions[9105]["race_control"]
    messages[0].update(category="SafetyCar", message="VSC DEPLOYED", flag=None, scope=None)
    messages[1].update(category="SafetyCar", message="NEW KIND OF CAR", flag=None, scope=None)
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    found = [
        i for i in harness.issues(summary.run_id) if i["rule"] == "unknown_safety_car_message"
    ]
    assert [i["severity"] for i in found] == ["warning"]
    assert "NEW KIND OF CAR" in found[0]["detail"]
    assert "VSC DEPLOYED" not in found[0]["detail"]


def test_an_invalid_record_with_a_date_is_reported(harness: Harness) -> None:
    messages = harness.fake.sessions[9105]["race_control"]
    messages[0]["lap_number"] = 999
    summary = harness.run(event_ids=frozenset({"2024-01"}))
    assert summary.status == "partial"
    errors = [i for i in harness.issues(summary.run_id) if i["severity"] == "error"]
    assert [i["rule"] for i in errors] == ["invalid_record"]
    assert errors[0]["entity_key"]["date"].startswith("2024-")


def test_cancelled_session_is_marked_cancelled(harness: Harness) -> None:
    fp3 = harness.fake.sessions[9103]
    fp3["session"]["is_cancelled"] = True
    for key in ("laps", "stints", "session_result", "drivers", "weather", "race_control"):
        fp3[key] = []
    harness.run(event_ids=frozenset({"2024-01"}))
    assert harness.rows(schema.session, session_id="2024-01-FP3")[0]["lifecycle"] == "cancelled"


def test_reference_rerun_keeps_openf1_confirmations(harness: Harness) -> None:
    harness.run()
    summary = harness.reference.run(seasons=(2024,), refresh=True)
    assert summary.status == "succeeded"
    session = harness.rows(schema.session, session_id="2024-02-FP1")[0]
    assert session["lifecycle"] == "completed"


def test_quality_report_flags_inconsistencies(harness: Harness) -> None:
    race = harness.fake.sessions[9105]
    race["laps"][0]["duration_sector_1"] = 31.0  # sectors no longer add up
    race["stints"][1]["lap_start"] = 3  # gap after stint 1
    # Car 7 retires on an unfinished 4th lap (no lap time): still matches 3 laps.
    race["laps"].append({**race["laps"][2], "lap_number": 4, "lap_duration": None})
    race["laps"].append({**race["laps"][3], "lap_number": 4})  # car 12: one lap too many
    harness.run(event_ids=frozenset({"2024-01"}))
    report = {row.session_id: row for row in timing_quality(harness.engine, 2024)}
    race_row = report["2024-01-R"]
    assert race_row.sector_sum_mismatches == 1
    assert race_row.stint_discontinuities == 1
    assert race_row.lap_count_mismatches == 1
    assert race_row.pit_without_out_lap == 0
    assert report["2024-01-FP1"].problems == []
    assert report["2024-02-R"].problems == ["not confirmed: no timing data"]
    text_report = format_report(2024, list(report.values()))
    assert "2024-01-R" in text_report
    assert "1 laps: sectors != lap time" in text_report
