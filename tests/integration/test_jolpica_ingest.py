"""End-to-end Jolpica reference ingestion against a fake server and a scratch database."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, func, select, text, update

from apex.core.clock import ManualClock
from apex.core.rate_limit import RateLimit, RateLimiter
from apex.domain.lineage import parse_lineage
from apex.domain.rules import load_season_rules
from apex.ingestion.jolpica_reference import (
    IngestSummary,
    JolpicaIngestConfig,
    ingest_jolpica_reference,
)
from apex.sources.http import PoliteHttpClient, RetryPolicy
from apex.storage import schema
from tests.fakes.jolpica import BASE_URL, FakeJolpica
from tests.unit.core.test_rate_limit import FakeSleeper

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
LINEAGE = parse_lineage((ROOT / "config/reference/team_lineage.toml").read_text(encoding="utf-8"))
RULES = load_season_rules(ROOT / "config/regulations")
NOW = datetime(2024, 6, 1, 12, tzinfo=UTC)
REF_TABLES = [
    schema.season,
    schema.circuit,
    schema.event,
    schema.session,
    schema.driver,
    schema.team,
    schema.team_season,
    schema.session_entry,
    schema.source_id_map,
]


def _truncate_all(engine: Engine) -> None:
    names = ", ".join(t.fullname for t in schema.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {names} CASCADE"))


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    """The shared scratch database, emptied before and after each test.

    Emptying afterwards matters: other tests downgrade the schema, which fails
    while rows use values added by later migrations (e.g. 'unconfirmed').
    """
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


class Harness:
    """Runs the pipeline with a manual clock, a fake server and a temp raw store."""

    def __init__(self, engine: Engine, raw_root: Path) -> None:
        self.engine = engine
        self.raw_root = raw_root
        self.clock = ManualClock(NOW)
        self.fake = FakeJolpica()

    def run(self, seasons: tuple[int, ...] = (2021, 2024), refresh: bool = False) -> IngestSummary:
        sleeper = FakeSleeper(self.clock)
        limiter = RateLimiter(
            [RateLimit(4, timedelta(seconds=1)), RateLimit(500, timedelta(hours=1))],
            self.clock,
            sleeper,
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
            return ingest_jolpica_reference(
                engine=self.engine,
                http=http,
                raw_root=self.raw_root,
                config=JolpicaIngestConfig(seasons=seasons, refresh=refresh),
                clock=self.clock,
                lineage=LINEAGE,
                rules=RULES,
            )
        finally:
            http.close()

    def count(self, table: Any) -> int:
        with self.engine.connect() as connection:
            return int(connection.execute(select(func.count()).select_from(table)).scalar_one())

    def issues(self, run_id: str) -> list[dict[str, Any]]:
        query = select(schema.data_quality_issue).where(
            schema.data_quality_issue.c.run_id == run_id
        )
        with self.engine.connect() as connection:
            return [dict(r) for r in connection.execute(query).mappings()]

    def lifecycle(self, session_id: str) -> tuple[str, Any, Any]:
        query = select(
            schema.session.c.lifecycle,
            schema.session.c.scheduled_date,
            schema.session.c.start_utc,
        ).where(schema.session.c.session_id == session_id)
        with self.engine.connect() as connection:
            row = connection.execute(query).one()
        return row[0], row[1], row[2]


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    return Harness(engine, tmp_path / "raw")


def test_first_run_loads_reference_data_with_provenance(harness: Harness) -> None:
    summary = harness.run()

    assert summary.status == "succeeded"
    counts = {t.name: harness.count(t) for t in REF_TABLES}
    assert counts == {
        "season": 3,
        "circuit": 2,
        "event": 4,
        "session": 20,
        "driver": 3,
        "team": 2,
        "team_season": 4,
        "session_entry": 21,
        "source_id_map": 2 + 4 + 3 + 2,
    }
    with harness.engine.connect() as connection:
        for table in REF_TABLES:
            rows: Sequence[Any] = connection.execute(
                select(table.c.ingestion_run_id).distinct()
            ).scalars().all()  # fmt: skip
            assert [str(r) for r in rows] == [summary.run_id], table.name
        providers: Sequence[str] = connection.execute(
            select(schema.event.c.source_provider).distinct()
        ).scalars().all()  # fmt: skip
        assert providers == ["jolpica"]
        run = connection.execute(select(schema.ingestion_run)).mappings().one()
    assert run["status"] == "succeeded"
    assert run["finished_at"] is not None
    assert run["params"] == {"seasons": [2021, 2024], "refresh": False}
    assert summary.stats["http_requests"] == len(harness.fake.requests)


def test_raw_responses_are_stored_unchanged_and_hashed(harness: Harness) -> None:
    summary = harness.run()
    with harness.engine.connect() as connection:
        artifacts = connection.execute(select(schema.raw_artifact)).mappings().all()
    assert len(artifacts) == summary.stats["http_requests"]
    for artifact in artifacts:
        content = (harness.raw_root / artifact["storage_path"]).read_bytes()
        assert hashlib.sha256(content).hexdigest() == artifact["sha256"]
        assert artifact["size_bytes"] == len(content)
        assert artifact["provider"] == "jolpica"
        assert "no licence" in artifact["licence_note"]
    sent = [r.content for r in harness.fake.requests]
    assert sent  # requests were made
    assert all(r.headers["User-Agent"] == "APEX-Test/1.0" for r in harness.fake.requests)


def test_session_details_and_lifecycles(harness: Harness) -> None:
    harness.run()
    # Finished race with results: completed. Practice has no result evidence.
    assert harness.lifecycle("2024-01-R")[0] == "completed"
    assert harness.lifecycle("2024-01-FP1")[0] == "unconfirmed"
    # Future sprint-qualifying weekend: scheduled, SQ present.
    assert harness.lifecycle("2024-02-SQ")[0] == "scheduled"
    assert harness.lifecycle("2024-02-R")[0] == "scheduled"
    # 2021 date-only sessions keep the date and leave the start unknown.
    lifecycle, day, start = harness.lifecycle("2021-02-FP2")
    assert (lifecycle, str(day), start) == ("unconfirmed", "2021-07-17", None)
    assert harness.lifecycle("2021-02-S")[0] == "completed"
    with harness.engine.connect() as connection:
        formats: dict[str, str] = dict(
            connection.execute(select(schema.event.c.event_id, schema.event.c.format)).all()
        )
        lineage: dict[str, str] = dict(
            connection.execute(select(schema.team.c.team_id, schema.team.c.lineage_id)).all()
        )
        timezone: str | None = connection.execute(
            select(schema.circuit.c.timezone).distinct()
        ).scalar_one()
    assert formats == {
        "2021-01": "conventional",
        "2021-02": "sprint_2021",
        "2024-01": "conventional",
        "2024-02": "sprint_qualifying",
    }
    assert lineage == {"alphatauri": "toro_rosso", "testa_racing": "testa_racing"}
    assert timezone is None


def test_uncurated_lineage_is_reported(harness: Harness) -> None:
    summary = harness.run()
    rules = {(i["rule"], i["severity"]) for i in harness.issues(summary.run_id)}
    assert ("lineage_not_curated", "info") in rules
    assert not any(severity == "error" for _, severity in rules)


def test_second_run_makes_no_requests_and_no_changes(harness: Harness) -> None:
    harness.run()
    before = len(harness.fake.requests)
    summary = harness.run()
    assert summary.status == "succeeded"
    assert len(harness.fake.requests) == before
    assert summary.stats.get("http_requests", 0) == 0
    assert all(v == 0 for k, v in summary.stats.items() if k.endswith(("_inserted", "_updated")))
    assert summary.stats["session_unchanged"] == 20
    assert not [i for i in harness.issues(summary.run_id) if i["rule"] == "value_changed"]


def test_current_season_cache_expires_but_past_seasons_do_not(harness: Harness) -> None:
    harness.run()
    harness.clock.advance(timedelta(hours=25))
    before = len(harness.fake.requests)
    harness.run()
    paths = {r.url.path for r in harness.fake.requests[before:]}
    assert paths
    assert all("/2024/" in p or p.endswith("/seasons.json") for p in paths)


def test_upstream_change_updates_row_reports_it_and_keeps_both_raw_files(
    harness: Harness,
) -> None:
    harness.run()
    harness.fake.dataset[2021]["drivers"] = [
        {**d, "givenName": "Adaline"} if d["driverId"] == "ada_testa" else d
        for d in harness.fake.dataset[2021]["drivers"]
    ]
    summary = harness.run(seasons=(2021,), refresh=True)
    assert summary.status == "succeeded"
    assert summary.stats["driver_updated"] == 1
    changes = [i for i in harness.issues(summary.run_id) if i["rule"] == "value_changed"]
    assert len(changes) == 1
    assert "'Ada' -> 'Adaline'" in changes[0]["detail"]
    with harness.engine.connect() as connection:
        hashes: Sequence[str] = connection.execute(
            select(schema.raw_artifact.c.sha256)
            .where(schema.raw_artifact.c.endpoint == "2021/drivers.json")
            .distinct()
        ).scalars().all()  # fmt: skip
        row = connection.execute(
            select(schema.driver).where(schema.driver.c.driver_id == "ada_testa")
        ).mappings().one()  # fmt: skip
    assert len(hashes) == 2
    assert row["given_name"] == "Adaline"
    assert str(row["ingestion_run_id"]) == summary.run_id
    assert row["updated_at"] > row["created_at"]


def test_malformed_record_is_reported_and_run_is_partial(harness: Harness) -> None:
    del harness.fake.dataset[2024]["races"][1]["raceName"]
    summary = harness.run()
    assert summary.status == "partial"
    errors = [i for i in harness.issues(summary.run_id) if i["severity"] == "error"]
    assert {i["rule"] for i in errors} == {"invalid_record"}
    assert "raceName" in errors[0]["detail"]
    with harness.engine.connect() as connection:
        events: Sequence[str] = connection.execute(select(schema.event.c.event_id)).scalars().all()
    assert sorted(events) == ["2021-01", "2021-02", "2024-01"]


def test_fetch_failure_skips_only_that_season(harness: Harness) -> None:
    harness.fake.fail_status["2021/drivers.json"] = 404
    summary = harness.run()
    assert summary.status == "partial"
    failed = [i for i in harness.issues(summary.run_id) if i["rule"] == "fetch_failed"]
    assert [i["entity_key"] for i in failed] == [{"season": 2021}]
    with harness.engine.connect() as connection:
        years: Sequence[int] = (
            connection.execute(select(schema.event.c.year).distinct()).scalars().all()
        )
    assert years == [2024]


def test_completed_or_cancelled_lifecycle_is_never_downgraded(harness: Harness) -> None:
    harness.run()
    with harness.engine.begin() as connection:
        connection.execute(
            update(schema.session)
            .where(schema.session.c.session_id == "2024-01-FP1")
            .values(lifecycle="completed")
        )
    summary = harness.run(refresh=True)
    assert harness.lifecycle("2024-01-FP1")[0] == "completed"
    assert summary.stats.get("session_updated", 0) == 0


def test_missing_expected_session_is_reported_not_invented(harness: Harness) -> None:
    del harness.fake.dataset[2024]["races"][0]["ThirdPractice"]
    summary = harness.run(seasons=(2024,))
    missing = [
        i for i in harness.issues(summary.run_id) if i["rule"] == "expected_session_missing"
    ]
    assert len(missing) == 1
    assert "FP3" in missing[0]["detail"]
    with harness.engine.connect() as connection:
        found = connection.execute(
            select(schema.session.c.session_id).where(schema.session.c.session_id == "2024-01-FP3")
        ).first()
    assert found is None
