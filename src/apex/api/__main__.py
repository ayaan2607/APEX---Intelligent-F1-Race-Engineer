"""``python -m apex.api``: serve the API on this computer."""

from __future__ import annotations

import sys

import uvicorn

from apex.api.app import create_app
from apex.core.settings import ConfigurationError, Settings


def main() -> int:
    """Serve until stopped."""
    settings = Settings()
    try:
        app = create_app(settings)
    except ConfigurationError as error:
        print(error, file=sys.stderr)
        return 2
    uvicorn.run(app, host=settings.api_host, port=settings.api_port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
