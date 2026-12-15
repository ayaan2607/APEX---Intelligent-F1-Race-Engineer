"""Storing pit windows in strategy.pit_window (scratch database)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from apex.domain.enums import EventFormat, Provider
from apex.simulation.snapshot import RaceSnapshot
from apex.storage import schema
from apex.strategy.pit_window import PitWindowEvaluator, WindowConfig
from apex.strategy.runs import LapWindows, WindowContext, store_windows
from tests.integration.test_openf1_ingest import _truncate_all
from tests.unit.strategy.test_pit_window import setup

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)
CONFIG = WindowConfig(iterations=100, seed=3)


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    _truncate_all(migrated_engine)
    run = uuid4()
    prov = {"source_provider": Provider.MANUAL.value, "ingestion_run_id": run}
    with migrated_engine.begin() as conn:
        conn.execute(
            insert(schema.ingestion_run).values(
                run_id=run, pipeline="test", code_version="test", started_at=T0, status="running"
            )
        )
        conn.execute(insert(schema.season).values(year=2025, **prov))
        conn.execute(insert(schema.circuit).values(circuit_id="test", name="Test", **prov))
        conn.execute(
            insert(schema.event).values(
                event_id="2025-01",
                year=2025,
                round=1,
                name="Test Grand Prix",
                circuit_id="test",
                format=EventFormat.CONVENTIONAL.value,
                **prov,
            )
        )
        for k in range(6):
            conn.execute(
                insert(schema.driver).values(
                    driver_id=f"d{k}", given_name="Test", family_name=f"Driver {k}", **prov
                )
            )
    yield migrated_engine
    _truncate_all(migrated_engine)


def _context() -> WindowContext:
    return WindowContext(
        bundle=None,  # type: ignore[arg-type]
        inputs=None,  # type: ignore[arg-type]
        pace=None,  # type: ignore[arg-type]
        response=None,
        stop_spread=(-0.7, 2.7),
        versions={"response": "none"},
        seasons=(2023, 2024),
    )


class _Clock:
    def now(self) -> datetime:
        return T0


def test_windows_are_stored_with_versions_and_cutoff(engine: Engine) -> None:
    windows = PitWindowEvaluator(setup(gap=0.6), None, CONFIG).windows("d1")
    snapshot = RaceSnapshot("2025-01-R", "test", 10, 30, "green", 35.0, (), cutoff_utc=T0)
    found = [LapWindows(snapshot, windows), LapWindows(replace(snapshot, lap=11), [], "skipped")]
    stored = store_windows(engine, "2025-01", found, _context(), CONFIG, "test", _Clock())
    assert stored == 2
    with engine.connect() as conn:
        rows = conn.execute(select(schema.pit_window).order_by(schema.pit_window.c.kind)).all()
    assert [r.kind for r in rows] == ["overcut", "undercut"]
    undercut = rows[1]
    assert (undercut.focus_driver_id, undercut.rival_driver_id) == ("d1", "d0")
    assert undercut.lap == 10
    assert undercut.cutoff_utc == T0
    assert undercut.iterations == 100
    assert undercut.model_versions == {"response": "none"}
    assert len(undercut.options) == len(windows[0].options)
    assert undercut.assumptions["green_flag_only"] is True
    assert undercut.assumptions["p_gain_calibrated"] is False
    assert {"p_gain", "p_gain_raw"} <= set(undercut.options[0])
    if undercut.strongest_lap is not None:
        assert undercut.earliest_lap <= undercut.strongest_lap <= undercut.latest_lap


def test_window_constraints_reject_bad_rows(engine: Engine) -> None:
    row = {
        "pit_window_id": uuid4(),
        "event_id": "2025-01",
        "lap": 10,
        "focus_driver_id": "d1",
        "rival_driver_id": "d0",
        "kind": "undercut",
        "gap_s": 1.0,
        "options": [],
        "model_versions": {},
        "engine_version": 1,
        "iterations": 10,
        "seed": 1,
        "assumptions": {},
        "cutoff_utc": T0,
        "code_version": "test",
        "created_at": T0,
    }
    for bad in (
        {"kind": "pit"},
        {"rival_driver_id": "d1"},
        {"earliest_lap": 12},
        {"earliest_lap": 9, "strongest_lap": 9, "latest_lap": 9},
        {"p_gain": 1.5},
    ):
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                insert(schema.pit_window).values(**{**row, **bad, "pit_window_id": uuid4()})
            )
    with engine.begin() as conn:
        conn.execute(insert(schema.pit_window).values(**row))
