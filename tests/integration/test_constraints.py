"""Database constraints reject invalid reference data (scratch database, rolled back)."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, insert
from sqlalchemy.exc import IntegrityError

from apex.domain.enums import EventFormat, Provider, SessionLifecycle, SessionType
from apex.storage import schema

pytestmark = pytest.mark.integration

T0 = datetime(2024, 9, 1, 13, 0, tzinfo=UTC)


@pytest.fixture
def conn(migrated_engine: Engine) -> Iterator[Connection]:
    with migrated_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def run_id(conn: Connection) -> object:
    run = uuid4()
    conn.execute(
        insert(schema.ingestion_run).values(
            run_id=run, pipeline="test", code_version="test", started_at=T0, status="running"
        )
    )
    return run


def _prov(run_id: object) -> dict[str, Any]:
    return {"source_provider": Provider.MANUAL.value, "ingestion_run_id": run_id}


@pytest.fixture
def seeded(conn: Connection, run_id: object) -> object:
    conn.execute(insert(schema.season).values(year=2024, **_prov(run_id)))
    conn.execute(insert(schema.circuit).values(circuit_id="monza", name="Monza", **_prov(run_id)))
    conn.execute(
        insert(schema.event).values(
            event_id="2024-16",
            year=2024,
            round=16,
            name="Italian Grand Prix",
            circuit_id="monza",
            format=EventFormat.CONVENTIONAL.value,
            **_prov(run_id),
        )
    )
    return run_id


def _expect_rejected(conn: Connection, statement: Any) -> None:
    savepoint = conn.begin_nested()
    with pytest.raises(IntegrityError):
        conn.execute(statement)
    savepoint.rollback()


def test_valid_reference_rows_accepted(conn: Connection, seeded: object) -> None:
    for session_type in SessionType:
        conn.execute(
            insert(schema.session).values(
                session_id=f"2024-16-{session_type.value}",
                event_id="2024-16",
                session_type=session_type.value,
                lifecycle=SessionLifecycle.COMPLETED.value,
                **_prov(seeded),
            )
        )


@pytest.mark.parametrize("year", [1949, 2101])
def test_season_year_range(conn: Connection, run_id: object, year: int) -> None:
    _expect_rejected(conn, insert(schema.season).values(year=year, **_prov(run_id)))


def test_unknown_provider_rejected(conn: Connection, run_id: object) -> None:
    values = _prov(run_id) | {"source_provider": "wikipedia"}
    _expect_rejected(conn, insert(schema.season).values(year=2024, **values))


def test_missing_ingestion_run_rejected(conn: Connection) -> None:
    _expect_rejected(conn, insert(schema.season).values(year=2024, **_prov(uuid4())))


def test_invalid_session_type_rejected(conn: Connection, seeded: object) -> None:
    _expect_rejected(
        conn,
        insert(schema.session).values(
            session_id="2024-16-FP4",
            event_id="2024-16",
            session_type="FP4",
            lifecycle="completed",
            **_prov(seeded),
        ),
    )


def test_session_id_must_match_parts(conn: Connection, seeded: object) -> None:
    _expect_rejected(
        conn,
        insert(schema.session).values(
            session_id="2024-16-R",
            event_id="2024-16",
            session_type="Q",
            lifecycle="completed",
            **_prov(seeded),
        ),
    )


def test_event_id_must_match_year_and_round(conn: Connection, seeded: object) -> None:
    _expect_rejected(
        conn,
        insert(schema.event).values(
            event_id="2024-17",
            year=2024,
            round=18,
            name="x",
            circuit_id="monza",
            format="conventional",
            **_prov(seeded),
        ),
    )


def test_duplicate_event_rejected(conn: Connection, seeded: object) -> None:
    # event_id is derived from (year, round) by a CHECK, so a duplicate (year, round)
    # always collides on the primary key; uq_event_year_round is a second safeguard.
    _expect_rejected(
        conn,
        insert(schema.event).values(
            event_id="2024-16",
            year=2024,
            round=16,
            name="dup",
            circuit_id="monza",
            format="conventional",
            **_prov(seeded),
        ),
    )


def test_orphan_foreign_key_rejected(conn: Connection, seeded: object) -> None:
    _expect_rejected(
        conn,
        insert(schema.event).values(
            event_id="2024-17",
            year=2024,
            round=17,
            name="x",
            circuit_id="nowhere",
            format="conventional",
            **_prov(seeded),
        ),
    )


@pytest.mark.parametrize("bad_slug", ["Monza", "monza-2", "monza__x", "_monza"])
def test_slug_check(conn: Connection, run_id: object, bad_slug: str) -> None:
    _expect_rejected(
        conn, insert(schema.circuit).values(circuit_id=bad_slug, name="x", **_prov(run_id))
    )


def test_compound_allocation_checks(conn: Connection, seeded: object) -> None:
    good = {"event_id": "2024-16", "role": "soft", **_prov(seeded)}
    conn.execute(
        insert(schema.compound_allocation).values(
            pirelli_compound="C5", citation="https://press.pirelli.com/x", **good
        )
    )
    _expect_rejected(
        conn,
        insert(schema.compound_allocation).values(
            event_id="2024-16",
            role="medium",
            pirelli_compound="C9",
            citation="https://x.example",
            **_prov(seeded),
        ),
    )
    _expect_rejected(
        conn,
        insert(schema.compound_allocation).values(
            event_id="2024-16",
            role="hard",
            pirelli_compound="C3",
            citation="no link",
            **_prov(seeded),
        ),
    )


def test_raw_artifact_sha256_must_be_hex(conn: Connection, run_id: object) -> None:
    _expect_rejected(
        conn,
        insert(schema.raw_artifact).values(
            artifact_id=uuid4(),
            run_id=run_id,
            provider="jolpica",
            endpoint="seasons",
            storage_path="data/raw/x.json",
            sha256="XYZ",
            size_bytes=10,
            fetched_at=T0,
        ),
    )
