"""Tests for environment-based settings."""

import pytest

from apex.core.settings import ConfigurationError, Settings


def test_database_url_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APEX_DATABASE_URL", "postgresql://u:secret@localhost:5432/db")

    settings = Settings(_env_file=None)

    assert settings.require_database_url() == "postgresql://u:secret@localhost:5432/db"


def test_secret_is_not_exposed_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APEX_DATABASE_URL", "postgresql://u:secret@localhost:5432/db")

    settings = Settings(_env_file=None)

    assert "secret" not in repr(settings)


def test_missing_database_url_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APEX_DATABASE_URL", raising=False)

    settings = Settings(_env_file=None)

    with pytest.raises(ConfigurationError, match="APEX_DATABASE_URL"):
        settings.require_database_url()
