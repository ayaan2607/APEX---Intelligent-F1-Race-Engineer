import re
from enum import StrEnum

import pytest
from sqlalchemy import CheckConstraint, Table
from sqlalchemy.dialects import postgresql

from apex.core.settings import ConfigurationError
from apex.domain.enums import EventFormat, Provider, SessionType
from apex.storage import schema
from apex.storage.db import head_revision, normalise_database_url
from apex.storage.schema import metadata, sql_regex


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://u:p@h:5433/d", "postgresql+psycopg://u:p@h:5433/d"),
        ("postgres://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
        ("postgresql+psycopg://u:p@h/d", "postgresql+psycopg://u:p@h/d"),
    ],
)
def test_url_uses_psycopg3(url: str, expected: str) -> None:
    assert normalise_database_url(url) == expected


@pytest.mark.parametrize("url", ["postgresql+psycopg2://u@h/d", "sqlite:///x.db", "mysql://h/d"])
def test_other_urls_rejected(url: str) -> None:
    with pytest.raises(ConfigurationError):
        normalise_database_url(url)


def test_sql_regex_removes_non_capturing_groups() -> None:
    assert sql_regex(r"^(?:a|b)$") == r"^(a|b)$"
    with pytest.raises(ValueError, match="cannot be embedded"):
        sql_regex(r"^a:b$")


def _compiled_checks(table: Table) -> list[str]:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return [
        str(c.sqltext.compile(dialect=dialect))
        for c in table.constraints
        if isinstance(c, CheckConstraint)
    ]


def test_no_check_constraint_contains_bind_parameters() -> None:
    # SQLAlchemy would turn ':name' into a bind parameter and corrupt the regex.
    for table in metadata.tables.values():
        for sql in _compiled_checks(table):
            assert "%(" not in sql, (table.name, sql)
            assert "NULL[" not in sql, (table.name, sql)


@pytest.mark.parametrize(
    ("table", "column", "enum"),
    [
        (schema.session, "session_type", SessionType),
        (schema.event, "format", EventFormat),
        (schema.season, "source_provider", Provider),
    ],
)
def test_enum_checks_list_every_value(table: Table, column: str, enum: type[StrEnum]) -> None:
    checks = " ".join(_compiled_checks(table))
    clause = re.search(rf"{column} IN \(([^)]*)\)", checks)
    assert clause is not None
    assert set(re.findall(r"'([^']*)'", clause.group(1))) == {e.value for e in enum}


def test_schemas_so_far() -> None:
    assert {t.schema for t in metadata.tables.values()} == {
        "ref",
        "meta",
        "timing",
        "live",
        "ml",
        "strategy",
    }


def test_head_revision_is_current() -> None:
    assert head_revision() == "0016"
