"""End-to-end telemetry ingestion against the fake OpenF1 server and a scratch database."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from sqlalchemy import Engine, func, select

from apex.core.rate_limit import RateLimit, RateLimiter
from apex.domain.enums import SessionType, TelemetryKind
from apex.ingestion.telemetry import (
    FORMAT_VERSION,
    TelemetryConfig,
    TelemetrySummary,
    ingest_telemetry,
)
from apex.ingestion.telemetry_report import format_manifest, manifest_lines
from apex.sources.http import PoliteHttpClient, RetryPolicy
from apex.storage import schema
from apex.storage.parquet_store import file_sha256
from tests.fakes.openf1 import BASE_URL, SimulatedCrashError
from tests.integration.test_openf1_ingest import Harness as TimingHarness
from tests.unit.core.test_rate_limit import FakeSleeper

pytestmark = pytest.mark.integration

RACE = "2024-01-R"
RACE_KEY = 9105
CAR, LOCATION = TelemetryKind.CAR_DATA, TelemetryKind.LOCATION


class Harness:
    """Loads fake reference data and OpenF1 timing, then runs telemetry ingestion."""

    def __init__(self, engine: Engine, tmp_path: Path) -> None:
        self.timing = TimingHarness(engine, tmp_path / "raw")
        summary = self.timing.run()
        assert summary.status == "succeeded"
        self.engine = engine
        self.fake = self.timing.fake
        self.clock = self.timing.clock
        self.raw_root = tmp_path / "raw"
        self.processed = tmp_path / "processed"

    def run(
        self,
        events: frozenset[str] | None = frozenset({"2024-01"}),
        sessions: frozenset[SessionType] | None = frozenset({SessionType.R}),
        kinds: tuple[TelemetryKind, ...] = (CAR, LOCATION),
        refresh: bool = False,
    ) -> TelemetrySummary:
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
            return ingest_telemetry(
                engine=self.engine,
                http=http,
                raw_root=self.raw_root,
                processed_root=self.processed,
                config=TelemetryConfig(
                    seasons=(2024,),
                    event_ids=events,
                    session_types=sessions,
                    kinds=kinds,
                    refresh=refresh,
                ),
                clock=self.clock,
            )
        finally:
            http.close()

    def manifest(self, session_id: str = RACE, kind: TelemetryKind = CAR) -> dict[str, Any]:
        t = schema.telemetry_manifest
        with self.engine.connect() as connection:
            row = (
                connection.execute(
                    select(t).where(t.c.session_id == session_id, t.c.kind == kind.value)
                )
                .mappings()
                .one()
            )
        return dict(row)

    def parquet(self, kind: TelemetryKind = CAR, session_id: str = RACE) -> Path:
        return self.processed / str(self.manifest(session_id, kind)["parquet_path"])

    def issues(self, run_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.timing.rows(schema.data_quality_issue, run_id=run_id)]

    def rules(self, run_id: str) -> set[str]:
        return {issue["rule"] for issue in self.issues(run_id)}

    def count(self, table: Any, **where: Any) -> int:
        return self.timing.count(table, **where)


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    return Harness(engine, tmp_path)


@pytest.fixture
def engine(migrated_engine: Engine) -> Any:
    from tests.integration.test_openf1_ingest import _truncate_all

    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


def test_race_streams_are_downloaded_validated_and_indexed(harness: Harness) -> None:
    summary = harness.run()

    assert summary.status == "succeeded", harness.issues(summary.run_id)
    assert summary.stats["streams_completed"] == 2
    for kind in (CAR, LOCATION):
        entry = harness.manifest(kind=kind)
        expected = harness.fake.telemetry_rows(RACE_KEY, kind.value)
        assert entry["status"] == "complete"
        assert entry["windows_cached"] == entry["windows_planned"] == 48  # 13:30-17:30
        assert entry["windows_failed"] == 0
        assert entry["row_count"] == len(expected)
        assert (entry["driver_count"], entry["drivers_expected"]) == (3, 3)
        assert entry["format_version"] == FORMAT_VERSION
        path = harness.processed / entry["parquet_path"]
        assert entry["parquet_path"] == (
            f"telemetry/kind={kind.value}/season=2024/session_id={RACE}/data.parquet"
        )
        assert file_sha256(path) == entry["parquet_sha256"]
        frame = pl.read_parquet(path)
        assert frame.height == len(expected)
        assert frame["driver_id"].null_count() == 0
    car = pl.read_parquet(harness.parquet(CAR))
    first = harness.fake.telemetry_rows(RACE_KEY, "car_data")[0]
    assert car.row(0, named=True)["speed"] == first["speed"]
    # 3 cars, 3 laps each except car 33 (2): every lap has an interval and samples.
    assert harness.count(schema.lap_telemetry, session_id=RACE) == 8
    assert harness.manifest()["validation"]["laps"]["aggregated"] == 8
    assert summary.stats["peak_memory_mb"] > 0


def test_lap_aggregates_match_the_samples(harness: Harness) -> None:
    harness.run(kinds=(CAR,))

    rows = harness.timing.rows(schema.lap_telemetry, session_id=RACE)
    lap = next(r for r in rows if r["lap_number"] == 1 and r["driver_id"] == "ada_testa")
    # Lap 1 starts at +90 s and lasts 90.5 s, but lap 2 starts at +180 s, so lap 1 is
    # [+90 s, +180 s): 1 Hz samples at 90..179 s -> 90 samples.
    assert lap["samples"] == 90
    assert lap["max_gap_s"] == pytest.approx(1.0)
    assert lap["speed_max_kph"] == 249
    assert lap["source_provider"] == "apex_derived"
    assert 0 < lap["brake_frac"] < 1
    assert lap["gear_changes"] == 89


def test_rerun_skips_complete_sessions_and_downloads_nothing(harness: Harness) -> None:
    harness.run()
    hashes = {kind: file_sha256(harness.parquet(kind)) for kind in (CAR, LOCATION)}
    requests_before = len(harness.fake.requests)

    summary = harness.run()

    assert summary.stats["streams_skipped_complete"] == 2
    assert summary.stats.get("http_requests", 0) == 0
    assert len(harness.fake.requests) == requests_before
    assert {kind: file_sha256(harness.parquet(kind)) for kind in (CAR, LOCATION)} == hashes


def test_truncated_response_is_retried_and_never_cached(harness: Harness) -> None:
    harness.fake.truncate_once.add(("car_data", "2024-03-02T15:00:00"))

    summary = harness.run(kinds=(CAR,))

    assert summary.status == "succeeded"
    assert summary.stats["invalid_responses"] == 1
    assert harness.manifest()["status"] == "complete"
    raw = harness.count(schema.raw_artifact, endpoint="car_data")
    assert raw == harness.manifest()["windows_planned"]  # one valid artifact per window


def test_failed_window_leaves_no_file_and_is_retried_alone(harness: Harness) -> None:
    harness.fake.truncate.add(("car_data", "2024-03-02T15:00:00"))
    summary = harness.run(kinds=(CAR,))

    entry = harness.manifest()
    assert summary.status == "partial"
    assert "telemetry_windows_failed" in harness.rules(summary.run_id)
    assert (entry["status"], entry["windows_failed"], entry["parquet_path"]) == ("failed", 1, None)
    assert entry["windows_cached"] == entry["windows_planned"] - 1
    assert harness.count(schema.lap_telemetry) == 0

    harness.fake.truncate.clear()
    summary = harness.run(kinds=(CAR,))

    assert summary.status == "succeeded"
    assert summary.stats["http_requests"] == 1  # only the failed window
    entry = harness.manifest()
    assert (entry["status"], entry["attempts"]) == ("complete", 2)


def test_interrupted_run_resumes_without_repeating_downloads(harness: Harness) -> None:
    harness.fake.crash_on_request = 10
    with pytest.raises(SimulatedCrashError):
        harness.run(kinds=(CAR,))
    entry = harness.manifest()
    assert (entry["status"], entry["windows_cached"]) == ("partial", 9)

    harness.fake.crash_on_request = None
    harness.fake.telemetry_requests = 0
    summary = harness.run(kinds=(CAR,))

    assert summary.status == "succeeded"
    assert summary.stats["cache_hits"] >= 9
    assert harness.fake.telemetry_requests == entry["windows_planned"] - 9
    assert harness.manifest()["status"] == "complete"


def test_damaged_file_is_rebuilt_identically_from_the_raw_cache(harness: Harness) -> None:
    harness.run(kinds=(CAR,))
    path = harness.parquet()
    original = file_sha256(path)
    path.write_bytes(b"damaged")

    summary = harness.run(kinds=(CAR,))

    assert "parquet_integrity" in harness.rules(summary.run_id)
    assert summary.stats.get("http_requests", 0) == 0
    assert file_sha256(path) == original == harness.manifest()["parquet_sha256"]


def test_anomalies_are_reported_and_values_kept(harness: Harness) -> None:
    rows = harness.fake.telemetry_rows(RACE_KEY, "car_data")
    rows[5]["throttle"] = 104
    rows.append(dict(rows[6]))  # exact duplicate
    rows.append({**rows[7], "speed": 1})  # same car and time, different value
    rows.append({**rows[8], "driver_number": 99})  # not entered in the session
    rows.sort(key=lambda r: r["date"])

    summary = harness.run(kinds=(CAR,))

    rules = harness.rules(summary.run_id)
    assert {
        "telemetry_value_out_of_range",
        "telemetry_duplicates",
        "telemetry_conflicting_samples",
        "telemetry_unmapped_car_number",
    } <= rules
    validation = harness.manifest()["validation"]
    assert validation["out_of_range"] == {"throttle": 1}
    assert validation["unmapped_car_numbers"] == [99]
    car = pl.read_parquet(harness.parquet())
    assert car.filter(pl.col("throttle") == 104).height == 1
    assert car.filter(pl.col("driver_number") == 99)["driver_id"].to_list() == [None]


def test_new_sessions_are_added_without_touching_existing_ones(harness: Harness) -> None:
    harness.run()
    before = {kind: harness.manifest(kind=kind) for kind in (CAR, LOCATION)}

    summary = harness.run(sessions=frozenset({SessionType.R, SessionType.Q}))

    assert summary.stats["streams_completed"] == 2  # qualifying only
    assert summary.stats["streams_skipped_complete"] == 2
    for kind in (CAR, LOCATION):
        assert harness.manifest(kind=kind) == before[kind]
        assert harness.manifest("2024-01-Q", kind)["status"] == "complete"
    report = format_manifest(2024, manifest_lines(harness.engine, 2024))
    assert "2024-01-Q" in report
    assert "4 streams, 4 complete" in report


def test_sessions_without_openf1_timing_are_reported(harness: Harness) -> None:
    summary = harness.run(events=frozenset({"2024-03"}), sessions=None)

    assert "timing_not_loaded" in harness.rules(summary.run_id) or (
        "no_sessions_selected" in harness.rules(summary.run_id)
    )
    with harness.engine.connect() as connection:
        count = connection.execute(
            select(func.count()).select_from(schema.telemetry_manifest)
        ).scalar_one()
    assert count == 0
