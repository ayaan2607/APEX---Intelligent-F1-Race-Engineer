"""Shared pytest options."""

from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--run-live-api`` for tests that call real external APIs."""
    parser.addoption(
        "--run-live-api",
        action="store_true",
        default=False,
        help="run tests marked live_api (they call real external services)",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip ``live_api`` tests unless ``--run-live-api`` is given."""
    if config.getoption("--run-live-api"):
        return
    skip = pytest.mark.skip(reason="needs --run-live-api")
    for item in items:
        if "live_api" in item.keywords:
            item.add_marker(skip)
