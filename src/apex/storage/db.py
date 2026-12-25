"""Database engine creation and schema-version checks.

The schema version is the Alembic revision recorded in ``public.alembic_version``.
Code refuses to run against a database whose revision differs from the newest
migration shipped with it.
"""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from apex.core.settings import ConfigurationError, Settings

MIGRATIONS_DIR = Path(__file__).with_name("migrations")

CONNECT_WITHIN_S = 5
"""An unreachable database is given up after this long, not after minutes."""

_PLAIN_SCHEMES = ("postgresql://", "postgres://")
_DRIVER_SCHEME = "postgresql+psycopg://"


class SchemaVersionError(RuntimeError):
    """Raised when the database schema is not at the expected revision."""


def normalise_database_url(url: str) -> str:
    """Return ``url`` using the psycopg 3 driver.

    SQLAlchemy maps a bare ``postgresql://`` URL to psycopg2, which APEX does not
    install, so plain URLs are rewritten to ``postgresql+psycopg://``.

    Args:
        url: A PostgreSQL URL.

    Returns:
        The URL with the psycopg 3 driver.

    Raises:
        ConfigurationError: If the URL is not PostgreSQL or names another driver.
    """
    if url.startswith(_DRIVER_SCHEME):
        return url
    for scheme in _PLAIN_SCHEMES:
        if url.startswith(scheme):
            return _DRIVER_SCHEME + url[len(scheme) :]
    raise ConfigurationError("APEX_DATABASE_URL must be a PostgreSQL URL using the psycopg driver")


def create_engine_from_url(url: str) -> Engine:
    """Create an engine for a PostgreSQL URL.

    Args:
        url: Connection URL (see :func:`normalise_database_url`).

    Returns:
        A SQLAlchemy engine; sessions use UTC.
    """
    return create_engine(
        normalise_database_url(url),
        pool_pre_ping=True,
        connect_args={"options": "-c timezone=UTC", "connect_timeout": CONNECT_WITHIN_S},
    )


def is_outage(error: SQLAlchemyError) -> bool:
    """Whether the database could not be used, rather than refused what it was given."""
    return isinstance(error, OperationalError | InterfaceError | PoolTimeoutError) or (
        isinstance(error, DBAPIError) and error.connection_invalidated
    )


def create_engine_from_settings(settings: Settings | None = None) -> Engine:
    """Create an engine from ``APEX_DATABASE_URL``.

    Args:
        settings: Settings to use; loaded from the environment when omitted.

    Returns:
        A SQLAlchemy engine.
    """
    return create_engine_from_url((settings or Settings()).require_database_url())


def alembic_config(url: str | None = None) -> Config:
    """Build an Alembic configuration pointing at the packaged migrations.

    Args:
        url: Database URL to migrate; when omitted, ``env.py`` reads settings.

    Returns:
        Alembic configuration.
    """
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    if url is not None:
        # ConfigParser interpolation treats '%' specially.
        config.set_main_option("sqlalchemy.url", normalise_database_url(url).replace("%", "%%"))
    return config


def head_revision() -> str:
    """Return the newest migration revision shipped with this code."""
    head = ScriptDirectory.from_config(alembic_config()).get_current_head()
    if head is None:
        raise SchemaVersionError("no migrations found")
    return head


def current_revision(engine: Engine) -> str | None:
    """Return the database's current revision, or ``None`` if unmigrated."""
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def assert_schema_current(engine: Engine) -> None:
    """Fail unless the database is at the newest migration.

    Args:
        engine: Engine for the database to check.

    Raises:
        SchemaVersionError: If the revisions differ.
    """
    expected, actual = head_revision(), current_revision(engine)
    if actual != expected:
        raise SchemaVersionError(
            f"database schema is at {actual!r}, code expects {expected!r}; "
            "run 'alembic upgrade head'"
        )
