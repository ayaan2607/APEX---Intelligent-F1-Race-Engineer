"""``python -m apex.dashboard``: serve the dashboard on this computer."""

from __future__ import annotations

import sys
from pathlib import Path

from streamlit.web import cli

from apex.core.settings import Settings


def main() -> None:
    """Serve until stopped. Streamlit's usage statistics stay off."""
    settings = Settings()
    sys.argv = [
        "streamlit",
        "run",
        str(Path(__file__).with_name("app.py")),
        f"--server.address={settings.dashboard_host}",
        f"--server.port={settings.dashboard_port}",
        "--server.headless=true",
        "--server.fileWatcherType=none",
        "--browser.gatherUsageStats=false",
        "--client.toolbarMode=minimal",
        "--client.showErrorDetails=none",
    ]
    cli.main()


if __name__ == "__main__":
    main()
