"""Application settings loaded from environment variables and an optional ``.env`` file.

Secrets are held as :class:`pydantic.SecretStr` so they are never printed in logs or
reprs. Environment variables take precedence over ``.env`` values.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class ConfigurationError(RuntimeError):
    """Raised when a required setting is missing or invalid."""


class Settings(BaseSettings):
    """APEX runtime settings.

    Attributes:
        database_url: PostgreSQL connection URL (``APEX_DATABASE_URL``). ``None`` when
            not configured; callers that need a database use :meth:`require_database_url`.
        data_dir: Root of local datasets (``APEX_DATA_DIR``); raw responses go in
            ``<data_dir>/raw``.
        jolpica_base_url: Jolpica API base URL (``APEX_JOLPICA_BASE_URL``).
        jolpica_requests_per_second: Client-side burst limit for Jolpica.
        jolpica_requests_per_hour: Client-side sustained limit for Jolpica.
        openf1_base_url: OpenF1 API base URL (``APEX_OPENF1_BASE_URL``).
        openf1_requests_per_second: Client-side burst limit for OpenF1.
        openf1_requests_per_minute: Client-side sustained limit for OpenF1.
        openf1_username, openf1_password: OpenF1 account with real-time access
            (``APEX_OPENF1_USERNAME``, ``APEX_OPENF1_PASSWORD``); only live mode needs it.
        api_host, api_port: Where the API listens. It has no login: keep it on this computer.
        api_allowed_hosts: Host names the API answers to (a JSON list in the environment).
        api_url: Where the dashboard finds the API (``APEX_API_URL``).
        dashboard_host, dashboard_port: Where the dashboard listens; no login either.
        follow_ghosts: Whether runs follow ghosts (``APEX_FOLLOW_GHOSTS``). Off: it
            missed targets in Milestone 34 and slows the advice.
    """

    model_config = SettingsConfigDict(
        env_prefix="APEX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: SecretStr | None = None
    data_dir: Path = Path("data")
    jolpica_base_url: str = "https://api.jolpi.ca/ergast/f1/"
    jolpica_requests_per_second: int = 4
    jolpica_requests_per_hour: int = 500
    openf1_base_url: str = "https://api.openf1.org/v1/"
    openf1_requests_per_second: int = 3
    openf1_requests_per_minute: int = 30
    openf1_username: SecretStr | None = None
    openf1_password: SecretStr | None = None
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    api_allowed_hosts: list[str] = ["127.0.0.1", "localhost"]
    api_url: str = "http://127.0.0.1:8000"
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8501
    follow_ghosts: bool = False

    def require_database_url(self) -> str:
        """Return the database URL, failing loudly if it is not configured.

        Returns:
            The PostgreSQL connection URL.

        Raises:
            ConfigurationError: If ``APEX_DATABASE_URL`` is not set.
        """
        if self.database_url is None:
            raise ConfigurationError(
                "APEX_DATABASE_URL is not set; copy .env.example to .env and configure it."
            )
        return self.database_url.get_secret_value()
