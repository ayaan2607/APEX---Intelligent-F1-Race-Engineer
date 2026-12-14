"""Jolpica vs OpenF1 reconciliation and the start-time precedence rule (F5)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from apex.core.rate_limit import RateLimit, RateLimiter
from apex.ingestion.reconciliation import (
    ReconciliationOutcome,
    format_reconciliation,
    reconcile_season,
)
from apex.sources.http import PoliteHttpClient, RetryPolicy
from apex.storage import schema
from tests.fakes import jolpica as fake_jolpica
from tests.integration.test_jolpica_timing import TIMEZONES
from tests.integration.test_openf1_ingest import Harness as OpenF1Harness
from tests.integration.test_openf1_ingest import engine  # noqa: F401  (fixture)
from tests.unit.core.test_rate_limit import FakeSleeper

pytestmark = pytest.mark.integration


class Harness(OpenF1Harness):
    """OpenF1-loaded 2024 data plus a reconciliation runner."""

    def reconcile(self, year: int = 2024) -> ReconciliationOutcome:
        jolpica = self.reference.fake
        limiter = RateLimiter(
            [RateLimit(4, timedelta(seconds=1)), RateLimit(500, timedelta(hours=1))],
            self.clock,
            FakeSleeper(self.clock),
        )
        http = PoliteHttpClient(
            base_url=fake_jolpica.BASE_URL,
            user_agent="APEX-Test/1.0",
            limiter=limiter,
            clock=self.clock,
            retry=RetryPolicy(max_attempts=2),
            transport=jolpica.transport(),
        )
        try:
            return reconcile_season(
                engine=self.engine,
                http=http,
                raw_root=self.raw_root,
                year=year,
                clock=self.clock,
                timezones=TIMEZONES,
            )
        finally:
            http.close()

    def session(self, session_id: str) -> dict[str, Any]:
        return dict(self.rows(schema.session, session_id=session_id)[0])


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:  # noqa: F811
    return Harness(engine, tmp_path / "raw")


def test_reconciliation_reports_only_real_differences(harness: Harness) -> None:
    harness.run()
    outcome = harness.reconcile()

    by_session = {c.session_id: c for c in outcome.comparisons}
    assert set(by_session) == {"2024-01-Q", "2024-01-R"}
    assert by_session["2024-01-Q"].differences == {}
    race = by_session["2024-01-R"]
    assert race.compared == {"result_drivers": 3, "laps": 8, "pit_stops": 3}
    # Seeded differences only: Borg's third lap (+0.1 s) and pit-lane time (+1 s).
    # Pit times agree, so local-time conversion matches OpenF1's UTC times.
    assert race.differences == {"lap_time": 1, "pit_lane_time": 1}
    assert outcome.summary.status == "succeeded"

    issues = harness.issues(outcome.summary.run_id)
    assert sorted(i["entity_key"]["aspect"] for i in issues) == ["lap_time", "pit_lane_time"]
    assert {i["rule"] for i in issues} == {"source_discrepancy"}
    assert "borg lap 3" in next(i["detail"] for i in issues if "lap_time" in i["detail"])
    # Nothing is written to the timing tables by reconciliation.
    assert {r["source_provider"] for r in harness.rows(schema.lap)} == {"openf1"}
    report = format_reconciliation(2024, outcome.comparisons)
    assert "2 sessions compared, 1 agree fully" in report


def test_session_missing_in_openf1_is_a_discrepancy(harness: Harness) -> None:
    harness.run(event_ids=frozenset({"2024-02"}))
    outcome = harness.reconcile()

    race = next(c for c in outcome.comparisons if c.session_id == "2024-01-R")
    assert race.differences["session_missing_in_openf1"] == 1
    assert race.differences["lap_only_jolpica"] == 8


def test_corroborated_openf1_start_replaces_jolpica_start(harness: Harness) -> None:
    # Jolpica lists the race a day early (as it did for Las Vegas 2024).
    race = harness.reference.fake.dataset[2024]["races"][0]
    race["date"] = "2024-03-01"
    harness.reference.run(seasons=(2024,), refresh=True)
    assert harness.session("2024-01-R")["start_utc"] == datetime(2024, 3, 1, 15, tzinfo=UTC)

    summary = harness.run()

    session = harness.session("2024-01-R")
    assert session["start_utc"] == datetime(2024, 3, 2, 15, tzinfo=UTC)
    assert session["scheduled_date"] == date(2024, 3, 2)
    assert session["start_utc_source"] == "openf1"
    with harness.engine.connect() as connection:
        event_start: Any = connection.execute(
            select(schema.event.c.race_start_utc).where(schema.event.c.event_id == "2024-01")
        ).scalar_one()
    assert event_start == datetime(2024, 3, 2, 15, tzinfo=UTC)
    corrected = [i for i in harness.issues(summary.run_id) if i["rule"] == "start_time_corrected"]
    assert [(i["entity_key"]["session_id"], i["severity"]) for i in corrected] == [
        ("2024-01-R", "warning")
    ]

    # A Jolpica rerun keeps the corrected start and reports its own value.
    rerun = harness.reference.run(seasons=(2024,), refresh=True)
    assert harness.session("2024-01-R")["start_utc"] == datetime(2024, 3, 2, 15, tzinfo=UTC)
    superseded = [
        i for i in harness.reference.issues(rerun.run_id) if i["rule"] == "superseded_value"
    ]
    assert [i["entity_key"]["session_id"] for i in superseded] == ["2024-01-R"]


def test_uncorroborated_start_difference_keeps_stored_value(harness: Harness) -> None:
    race = harness.reference.fake.dataset[2024]["races"][0]
    race["date"] = "2024-03-01"
    harness.reference.run(seasons=(2024,), refresh=True)
    # OpenF1 has no laps for the race, so its start is not backed by a first lap.
    harness.fake.sessions[9105]["laps"] = []

    summary = harness.run()

    session = harness.session("2024-01-R")
    assert session["start_utc"] == datetime(2024, 3, 1, 15, tzinfo=UTC)
    assert session["start_utc_source"] == "jolpica"
    rules = {i["rule"] for i in harness.issues(summary.run_id)}
    assert "start_time_differs" in rules
    assert "start_time_corrected" not in rules
