"""Feature-set builds from generated events, against fake OpenF1 timing in a scratch database."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import polars as pl
import pytest
from sqlalchemy import Engine, update

from apex.features import laps
from apex.ingestion.historical_events import EventBuildConfig, build_events
from apex.storage import schema
from apex.storage.parquet_store import ParquetStore
from apex.streaming.features import (
    SCHEMA,
    FeatureBuildConfig,
    FeatureBuildSummary,
    FeatureDefinitionError,
    build_features,
    feature_file_lines,
    format_feature_files,
)
from tests.integration.test_openf1_ingest import Harness, _truncate_all

pytestmark = pytest.mark.integration

RACE = "2024-01-R"


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


@pytest.fixture
def harness(engine: Engine, tmp_path: Path) -> Harness:
    harness = Harness(engine, tmp_path / "raw")
    assert harness.run().status == "succeeded"
    events = build_events(engine, EventBuildConfig(seasons=(2024,)), harness.clock)
    assert events.status == "succeeded"
    return harness


def _build(harness: Harness, root: Path, refresh: bool = False) -> FeatureBuildSummary:
    harness.clock.advance(timedelta(minutes=1))
    return build_features(
        harness.engine, root, FeatureBuildConfig(seasons=(2024,), refresh=refresh), harness.clock
    )


def test_race_sessions_are_built_indexed_and_checked(harness: Harness, tmp_path: Path) -> None:
    root = tmp_path / "processed"
    summary = _build(harness, root)

    assert summary.status == "succeeded", harness.issues(summary.run_id)
    # Races of both rounds and the sprint of round 2; practice and qualifying are
    # not selected by default.
    assert summary.stats["sessions_built"] == 3
    lines = feature_file_lines(harness.engine, 2024)
    assert [line["session_id"] for line in lines] == ["2024-01-R", "2024-02-R", "2024-02-S"]
    line = lines[0]
    frame = ParquetStore(root).read(line["relative_path"])
    assert frame.schema == SCHEMA
    # Three cars; laps 2 and 3, car 33 one lap down: 2 + 2 + 1 rows.
    assert frame.height == line["row_count"] == 5
    assert line["leakage_checks"] == 3
    assert line["findings"] == {"no_target_lap": 3}
    assert frame.filter(pl.col("features_as_of_utc") > pl.col("cutoff_utc")).height == 0
    out_laps = frame.filter(pl.col("label_is_pit_out_lap"))
    assert out_laps.height == 3
    assert set(out_laps["label_compound"]) == {"hard"}
    assert "2024-01-R" in format_feature_files(2024, lines)
    stored = harness.rows(schema.feature_set)
    assert [(r["feature_set"], r["version"]) for r in stored] == [(laps.FEATURE_SET, laps.VERSION)]


def test_rebuilds_are_skipped_or_byte_identical(harness: Harness, tmp_path: Path) -> None:
    root = tmp_path / "processed"
    _build(harness, root)
    first = {r["session_id"]: r["sha256"] for r in feature_file_lines(harness.engine, 2024)}

    unchanged = _build(harness, root)
    assert unchanged.stats["sessions_unchanged"] == 3

    forced = _build(harness, root, refresh=True)
    assert forced.stats["sessions_built"] == 3
    again = {r["session_id"]: r["sha256"] for r in feature_file_lines(harness.engine, 2024)}
    assert again == first


def test_a_damaged_file_is_rebuilt(harness: Harness, tmp_path: Path) -> None:
    root = tmp_path / "processed"
    _build(harness, root)
    line = feature_file_lines(harness.engine, 2024)[0]
    ParquetStore(root).path(line["relative_path"]).write_bytes(b"damaged")

    summary = _build(harness, root)

    assert summary.stats["sessions_built"] == 1
    assert summary.stats["sessions_unchanged"] == 2
    ParquetStore(root).verify(line["relative_path"], line["sha256"])


def test_a_changed_definition_needs_a_new_version(harness: Harness, tmp_path: Path) -> None:
    root = tmp_path / "processed"
    _build(harness, root)
    with harness.engine.begin() as connection:
        connection.execute(update(schema.feature_set).values(definition_sha256="0" * 64))

    with pytest.raises(FeatureDefinitionError, match="bump"):
        _build(harness, root)
