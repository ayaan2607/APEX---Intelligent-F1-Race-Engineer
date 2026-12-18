"""Files saved beside a model artefact (boosted trees) are covered by the registry."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, update

from apex.core.clock import ManualClock
from apex.models.registry import (
    _insert_version,
    checked_artefact,
    model_versions,
    record_companion_hashes,
)
from apex.models.tyre_training import file_sha256
from apex.storage import schema
from tests.integration.test_openf1_ingest import _truncate_all

pytestmark = pytest.mark.integration


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    yield migrated_engine
    _truncate_all(migrated_engine)


def _register(engine: Engine, data_dir: Path, *, booster: bool, version: int = 1) -> Path:
    directory = data_dir / "models" / "tyre" / f"v{version}"
    directory.mkdir(parents=True)
    artefact = directory / "model.json"
    artefact.write_text('{"model": "boosted"}\n', encoding="utf-8")
    if booster:
        (directory / "booster.joblib").write_bytes(b"trees")
    _insert_version(
        engine,
        data_dir,
        name="tyre",
        version=version,
        description="test",
        spec={},
        config={},
        config_sha256=f"{version}" * 64,
        data_sha256="0" * 64,
        files=0,
        rows=0,
        metrics={},
        artefact=artefact,
        code_version="abc",
        seed=0,
        run_id=None,
        clock=ManualClock(datetime(2026, 12, 18, tzinfo=UTC)),
        feature_set=None,
    )
    return directory


def _row(engine: Engine, version: int = 1) -> dict[str, object]:
    return next(r for r in model_versions(engine, "tyre") if r["version"] == version)


def test_registration_records_the_tree_file(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=True)

    row = _row(engine)
    assert row["companion_sha256"] == {"booster.joblib": file_sha256(directory / "booster.joblib")}
    assert checked_artefact(tmp_path, row) == directory / "model.json"


def test_a_model_without_trees_records_nothing(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=False)

    row = _row(engine)
    assert row["companion_sha256"] is None
    assert checked_artefact(tmp_path, row) == directory / "model.json"


def test_a_changed_tree_file_is_refused(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=True)
    (directory / "booster.joblib").write_bytes(b"other trees")

    with pytest.raises(ValueError, match=r"booster\.joblib does not match"):
        checked_artefact(tmp_path, _row(engine))


def test_a_missing_tree_file_is_refused(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=True)
    (directory / "booster.joblib").unlink()

    with pytest.raises(ValueError, match=r"booster\.joblib is missing"):
        checked_artefact(tmp_path, _row(engine))


def test_an_unrecorded_tree_file_is_refused_until_recorded(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=True)
    _register(engine, tmp_path, booster=False, version=2)
    with engine.begin() as conn:
        conn.execute(update(schema.model_version).values(companion_sha256=None))

    with pytest.raises(ValueError, match="not covered"):
        checked_artefact(tmp_path, _row(engine))

    recorded = record_companion_hashes(engine, tmp_path)

    expected = {"booster.joblib": file_sha256(directory / "booster.joblib")}
    assert recorded == [("tyre", 1, expected)]
    assert _row(engine)["companion_sha256"] == expected
    assert _row(engine, 2)["companion_sha256"] is None
    assert checked_artefact(tmp_path, _row(engine)) == directory / "model.json"
    assert record_companion_hashes(engine, tmp_path) == []


def test_recording_never_replaces_a_recorded_hash(engine: Engine, tmp_path: Path) -> None:
    directory = _register(engine, tmp_path, booster=True)
    before = _row(engine)["companion_sha256"]
    (directory / "booster.joblib").write_bytes(b"other trees")

    assert record_companion_hashes(engine, tmp_path) == []
    assert _row(engine)["companion_sha256"] == before
