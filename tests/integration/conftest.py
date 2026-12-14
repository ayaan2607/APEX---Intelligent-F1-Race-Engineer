"""Integration fixtures.

Migrations and constraint tests run in a throwaway database (``apex_test_<hex>``)
created on the configured server and dropped afterwards. The development database
named in ``APEX_DATABASE_URL`` is never modified by tests.
"""

from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from sqlalchemy import Engine
from sqlalchemy.engine import make_url

from apex.core.settings import Settings
from apex.storage.db import alembic_config, create_engine_from_url, normalise_database_url


@pytest.fixture(scope="session")
def admin_url() -> str:
    settings = Settings()
    if settings.database_url is None:
        pytest.skip("APEX_DATABASE_URL not configured; start Postgres and set it in .env")
    return settings.require_database_url()


@pytest.fixture(scope="session")
def scratch_database_url(admin_url: str) -> Iterator[str]:
    name = f"apex_test_{uuid4().hex[:12]}"
    plain = make_url(normalise_database_url(admin_url)).set(drivername="postgresql")
    conninfo = plain.render_as_string(hide_password=False)
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        yield plain.set(database=name).render_as_string(hide_password=False)
    finally:
        with psycopg.connect(conninfo, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="session")
def migrated_engine(scratch_database_url: str) -> Iterator[Engine]:
    command.upgrade(alembic_config(scratch_database_url), "head")
    engine = create_engine_from_url(scratch_database_url)
    try:
        yield engine
    finally:
        engine.dispose()
