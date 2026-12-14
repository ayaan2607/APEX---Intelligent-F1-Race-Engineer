"""Integration test: the PostgreSQL service from docker-compose is reachable."""

import psycopg
import pytest

from apex.core.settings import Settings

pytestmark = pytest.mark.integration


@pytest.fixture
def database_url() -> str:
    settings = Settings()
    if settings.database_url is None:
        pytest.skip("APEX_DATABASE_URL not configured; start Postgres and set it in .env")
    return settings.require_database_url()


def test_postgres_accepts_connections_and_reports_version(database_url: str) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as conn:
        row = conn.execute("SHOW server_version_num").fetchone()

    assert row is not None
    assert int(row[0]) >= 170000, "APEX targets PostgreSQL 17+"


def test_database_uses_utc(database_url: str) -> None:
    with psycopg.connect(database_url, connect_timeout=5) as conn:
        row = conn.execute("SHOW timezone").fetchone()

    assert row is not None
    assert row[0] in {"UTC", "Etc/UTC"}
