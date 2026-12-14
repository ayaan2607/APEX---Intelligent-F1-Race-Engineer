"""End-to-end Jolpica timing ingestion against a fake server and a scratch database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, insert, select, text

from apex.core.rate_limit import RateLimit, RateLimiter
from apex.domain.timezones import CircuitTimezones
from apex.ingestion.jolpica_reference import IngestSummary
from apex.ingestion.jolpica_timing import JolpicaTimingConfig, ingest_jolpica_timing
from apex.ingestion.timing_quality import timing_quality
from apex.sources.http import PoliteHttpClient, RetryPolicy
from apex.storage import schema
from tests.fakes.jolpica import BASE_URL
from tests.integration.test_jolpica_ingest import Harness as JolpicaHarness
from tests.unit.core.test_rate_limit import FakeSleeper

pytestmark = pytest.mark.integration

AFTER_SEASON = datetime(2024, 8, 1, tzinfo=UTC)
TIMEZONES = CircuitTimezones.model_validate(
    {
        "circuits": {"test_oval": "Europe/London", "fake_ring": "America/Los_Angeles"},
        "sources": {"iana": "https://www.iana.org/time-zones"},
    }
)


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
    """Loads fake Jolpica reference data, then runs the Jolpica timing pipeline."""

    def __init__(self, engine: Engine, raw_root: Path) -> None:
        self.engine = engine
        self.reference = JolpicaHarness(engine, raw_root)
        self.reference.clock.set(AFTER_SEASON)
        self.reference.run(seasons=(2021, 2024))
        self.clock = self.reference.clock
        self.fake = self.reference.fake
        self.raw_root = raw_root
        self.timezones = TIMEZONES

    def run(self, seasons: tuple[int, ...] = (2021,), refresh: bool = False) -> IngestSummary:
        self.fake.requests.clear()
        limiter = RateLimiter(
            [RateLimit(4, timedelta(seconds=1)), RateLimit(500, timedelta(hours=1))],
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
            return ingest_jolpica_timing(
                engine=self.engine,
                http=http,
                raw_root=self.raw_root,
                config=JolpicaTimingConfig(seasons=seasons, refresh=refresh),
                clock=self.clock,
                timezones=self.timezones,
            )
        finally:
            http.close()

    def rows(self, table: Any, **where: Any) -> list[dict[str, Any]]:
        query = select(table)
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with self.engine.connect() as connection:
            return [dict(r) for r in connection.execute(query).mappings()]

    def issues(self, run_id: str) -> list[dict[str, Any]]:
        return self.rows(schema.data_quality_issue, run_id=run_id)

    def rules(self, run_id: str) -> set[str]:
        return {i["rule"] for i in self.issues(run_id)}


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    return Harness(engine, tmp_path / "raw")


def test_loads_results_laps_and_pit_stops(harness: Harness) -> None:
    summary = harness.run()

    assert summary.status == "succeeded", harness.issues(summary.run_id)
    assert summary.stats["events_loaded"] == 2
    # Results: R and Q in both rounds, S in round 2. Laps: 3+3+1 and 3x3. Pits: round 1.
    assert summary.stats["session_result_inserted"] == 15
    assert summary.stats["lap_inserted"] == 7 + 9
    assert summary.stats["pit_stop_inserted"] == 3
    for table in (schema.session_result, schema.lap, schema.pit_stop):
        assert {r["source_provider"] for r in harness.rows(table)} == {"jolpica"}


def test_values_are_translated_as_documented(harness: Harness) -> None:
    harness.run()

    laps = {
        (r["driver_id"], r["lap_number"]): r
        for r in harness.rows(schema.lap, session_id="2021-01-R")
    }
    assert laps[("borg", 1)]["lap_time_s"] == 90.7  # "1:30.700"
    assert laps[("borg", 1)]["position"] == 2
    assert laps[("cy_example", 1)]["sector1_s"] is None  # Jolpica has no sectors
    assert laps[("ada_testa", 2)]["is_pit_out_lap"] is None

    results = {(r["session_id"], r["driver_id"]): r for r in harness.rows(schema.session_result)}
    retired = results[("2021-01-R", "cy_example")]
    assert (retired["position"], retired["position_text"], retired["status_raw"]) == (
        None,
        "R",
        "Engine",
    )
    assert (retired["dnf"], retired["dns"], retired["dsq"]) == (True, False, False)
    winner = results[("2021-01-R", "ada_testa")]
    assert (winner["position"], winner["duration_s"], winner["grid"]) == (1, 271.5, 1)
    second = results[("2021-01-R", "borg")]
    assert (second["gap_to_leader_s"], second["gap_to_leader_raw"]) == (1.234, '"+1.234"')
    quali = results[("2021-01-Q", "cy_example")]
    assert (quali["q1_s"], quali["q2_s"], quali["q3_s"]) == (90.4, None, None)


def test_pit_times_are_converted_across_daylight_saving(harness: Harness) -> None:
    summary = harness.run()

    stops = {(r["driver_id"], r["stop_number"]): r for r in harness.rows(schema.pit_stop)}
    # 2021-03-28: the UK moved to BST at 01:00 UTC, so 14:01:40 local is 13:01:40 UTC.
    first = stops[("ada_testa", 1)]
    assert first["time_utc"] == datetime(2021, 3, 28, 13, 1, 40, tzinfo=UTC)
    assert (first["time_local_raw"], first["lane_s"], first["lap_number"]) == (
        "14:01:40",
        22.5,
        1,
    )
    assert stops[("borg", 2)]["lane_s"] == 1501.2  # "25:01.200", kept as given
    long_stops = [i for i in harness.issues(summary.run_id) if i["rule"] == "long_pit_stop"]
    assert [i["entity_key"]["driver_id"] for i in long_stops] == ["borg"]


def test_second_run_makes_no_requests_and_no_changes(harness: Harness) -> None:
    harness.run()
    summary = harness.run()

    assert summary.status == "succeeded"
    assert summary.stats.get("http_requests", 0) == 0
    assert harness.fake.requests == []
    for table in ("session_result", "lap", "pit_stop"):
        assert summary.stats[f"{table}_inserted"] == 0
        assert summary.stats[f"{table}_updated"] == 0


def test_openf1_seasons_are_refused(harness: Harness) -> None:
    summary = harness.run(seasons=(2024,))

    assert summary.status == "partial"
    assert "season_has_openf1_timing" in harness.rules(summary.run_id)
    assert harness.rows(schema.lap) == []


def test_pit_stops_without_time_zone_are_reported_not_guessed(harness: Harness) -> None:
    harness.timezones = CircuitTimezones.model_validate(
        {"circuits": {}, "sources": {"iana": "https://www.iana.org/time-zones"}}
    )
    summary = harness.run()

    assert summary.status == "partial"
    assert "pit_time_unconvertible" in harness.rules(summary.run_id)
    assert harness.rows(schema.pit_stop) == []
    assert len(harness.rows(schema.lap)) == 16  # everything else still stored


def test_unresolved_driver_and_invalid_lap_time_are_reported(harness: Harness) -> None:
    season = harness.fake.dataset[2021]
    season["laps"][2]["ada_testa"][1] = "not a time"
    season["pitstops"][1].append(("nobody_known", 2, 1, "14:03:00", "22.0"))
    summary = harness.run()

    assert summary.status == "partial"
    issues = harness.issues(summary.run_id)
    assert {"invalid_record", "unresolved_driver"} <= {i["rule"] for i in issues}
    assert len(harness.rows(schema.lap, session_id="2021-02-R")) == 8
    assert len(harness.rows(schema.pit_stop)) == 3


def test_pit_stop_before_race_start_flags_the_start_time(harness: Harness) -> None:
    # Local 13:30 is 12:30Z, half an hour before the recorded 13:00Z start.
    harness.fake.dataset[2021]["pitstops"][1].append(("cy_example", 1, 1, "13:30:00", "22.0"))
    summary = harness.run()

    issues = [i for i in harness.issues(summary.run_id) if i["rule"] == "pit_before_race_start"]
    assert [(i["severity"], i["entity_key"]["session_id"]) for i in issues] == [
        ("warning", "2021-01-R")
    ]
    assert "earliest by 30 min" in issues[0]["detail"]
    assert len(harness.rows(schema.pit_stop)) == 4  # stored as given, not altered


def test_stray_lap_after_retirement_is_reported_not_stored(harness: Harness) -> None:
    harness.fake.dataset[2021]["stray_laps"] = {1: [(3, "cy_example", "1:30.900")]}
    summary = harness.run()

    issues = [i for i in harness.issues(summary.run_id) if i["rule"] == "lap_after_retirement"]
    assert [i["severity"] for i in issues] == ["warning"]
    assert "cy_example lap 3 (result: 1 laps)" in issues[0]["detail"]
    cy_laps = harness.rows(schema.lap, session_id="2021-01-R", driver_id="cy_example")
    assert [row["lap_number"] for row in cy_laps] == [1]


def test_session_with_another_source_is_not_overwritten(harness: Harness) -> None:
    with harness.engine.begin() as connection:
        run: Any = connection.execute(select(schema.ingestion_run.c.run_id).limit(1)).scalar_one()
        connection.execute(
            insert(schema.lap),
            [
                {
                    "session_id": "2021-01-R",
                    "driver_id": "ada_testa",
                    "lap_number": 1,
                    "lap_time_s": 91.0,
                    "source_provider": "openf1",
                    "ingestion_run_id": run,
                }
            ],
        )
    summary = harness.run()

    assert "session_has_other_source" in harness.rules(summary.run_id)
    laps = harness.rows(schema.lap, session_id="2021-01-R")
    assert [(r["source_provider"], r["lap_time_s"]) for r in laps] == [("openf1", 91.0)]
    assert len(harness.rows(schema.lap, session_id="2021-02-R")) == 9


def test_quality_report_expects_only_what_jolpica_provides(harness: Harness) -> None:
    harness.run()

    report = {row.session_id: row for row in timing_quality(harness.engine, 2021)}
    assert report["2021-01-R"].problems == []
    assert report["2021-02-R"].problems == []
    assert report["2021-01-FP1"].problems == []  # no practice data from Jolpica
    assert report["2021-01-R"].pit_without_out_lap == 0
