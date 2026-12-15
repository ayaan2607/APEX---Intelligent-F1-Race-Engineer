"""Storing scenarios and simulation runs in the strategy schema (scratch database)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from apex.domain.enums import EventFormat, Provider
from apex.simulation.engine import simulate
from apex.simulation.runs import ENGINE_VERSION, store_run
from apex.storage import schema
from apex.storage.schema import ScenarioKind
from tests.integration.test_openf1_ingest import _truncate_all
from tests.unit.simulation.test_engine import race

pytestmark = pytest.mark.integration

T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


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
    yield migrated_engine
    _truncate_all(migrated_engine)


def test_store_run_records_scenario_and_run(engine: Engine) -> None:
    setup = race()
    result = simulate(setup, iterations=50, seed=3)
    run_id, scenario_id, summary = store_run(
        engine,
        setup,
        result,
        ScenarioKind.PREDICTED,
        "2025-01 assumed strategies",
        {"start": "v1"},
        {"strategies": "assumed"},
        "test",
        T0,
        T0,
    )
    with engine.connect() as conn:
        scenario = conn.execute(select(schema.scenario)).one()
        run = conn.execute(select(schema.simulation_run)).one()
    assert scenario.scenario_id == scenario_id
    assert scenario.kind == "PREDICTED"
    assert scenario.strategies["d0"] == [[0, "medium"], [15, "hard"]]
    assert run.simulation_run_id == run_id
    assert run.scenario_id == scenario_id
    assert run.engine_version == ENGINE_VERSION
    assert run.seed == 3
    assert run.iterations == 50
    assert len(run.setup_sha256) == 64
    assert len(run.summary["cars"]) == len(summary) == 6
    # The same setup hashes the same way.
    _, _, _ = store_run(
        engine, setup, result, ScenarioKind.ACTUAL, "again", {}, {}, "test", T0, T0
    )
    with engine.connect() as conn:
        hashes: list[str] = list(
            conn.execute(select(schema.simulation_run.c.setup_sha256)).scalars().all()
        )
    assert len(set(hashes)) == 1


def test_scenario_kind_is_constrained(engine: Engine) -> None:
    with pytest.raises(IntegrityError), engine.begin() as conn:
        conn.execute(
            insert(schema.scenario).values(
                scenario_id=uuid4(),
                event_id="2025-01",
                kind="GUESS",
                name="bad",
                strategies={},
                assumptions={},
                created_at=T0,
            )
        )
