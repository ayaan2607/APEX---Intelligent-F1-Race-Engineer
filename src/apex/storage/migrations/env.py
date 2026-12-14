"""Alembic environment for APEX migrations."""

from __future__ import annotations

import re
from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection

from apex.storage.db import create_engine_from_settings, create_engine_from_url
from apex.storage.schema import EVENT_LOG_PARTITION_PATTERN, SCHEMAS, metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _include_name(name: str | None, type_: str, parent_names: object) -> bool:
    # Only compare APEX-owned schemas when autogenerating.
    if type_ == "schema":
        return name in SCHEMAS
    if type_ == "table" and name is not None:
        return re.match(EVENT_LOG_PARTITION_PATTERN, name) is None
    return True


def _configure(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=metadata,
        include_schemas=True,
        include_name=_include_name,
        compare_type=True,
        transaction_per_migration=True,
    )


def run_migrations_online() -> None:
    """Run migrations against a live database."""
    url = config.get_main_option("sqlalchemy.url")
    engine = create_engine_from_url(url) if url else create_engine_from_settings()
    try:
        with engine.connect() as connection:
            _configure(connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("offline (SQL script) migrations are not supported")
run_migrations_online()
