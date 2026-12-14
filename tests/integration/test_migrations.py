"""Migration lifecycle and drift tests (run in a scratch database)."""

import re

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, inspect

from apex.storage.db import (
    SchemaVersionError,
    alembic_config,
    assert_schema_current,
    create_engine_from_url,
    current_revision,
)
from apex.storage.schema import EVENT_LOG_PARTITION_PATTERN, SCHEMAS, metadata

pytestmark = pytest.mark.integration


def _include_name(name: str | None, type_: str, parent_names: object) -> bool:
    if type_ == "schema":
        return name in SCHEMAS
    if type_ == "table" and name is not None:
        return re.match(EVENT_LOG_PARTITION_PATTERN, name) is None
    return True


def test_schema_matches_table_definitions(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"include_schemas": True, "include_name": _include_name, "compare_type": True},
        )
        diff = compare_metadata(context, metadata)
    assert diff == []


def test_schema_is_current_after_upgrade(migrated_engine: Engine) -> None:
    assert_schema_current(migrated_engine)
    names = set(inspect(migrated_engine).get_table_names(schema="ref"))
    assert {"season", "event", "session", "session_entry", "source_id_map"} <= names


def test_downgrade_and_upgrade_cycle(scratch_database_url: str) -> None:
    config = alembic_config(scratch_database_url)
    engine = create_engine_from_url(scratch_database_url)
    try:
        command.downgrade(config, "base")
        assert current_revision(engine) is None
        remaining = set(inspect(engine).get_schema_names()) & set(SCHEMAS)
        assert remaining == set()
        with pytest.raises(SchemaVersionError, match="alembic upgrade head"):
            assert_schema_current(engine)
        command.upgrade(config, "head")
        assert_schema_current(engine)
    finally:
        engine.dispose()
