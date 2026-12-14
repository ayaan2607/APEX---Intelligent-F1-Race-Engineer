"""Smoke tests for the package skeleton and its layer packages."""

import importlib

import pytest

import apex

LAYER_PACKAGES = [
    "apex.core",
    "apex.domain",
    "apex.sources.fastf1",
    "apex.sources.openf1",
    "apex.sources.jolpica",
    "apex.sources.weather",
    "apex.ingestion",
    "apex.storage",
    "apex.racestate",
    "apex.features",
    "apex.models",
    "apex.intelligence",
    "apex.simulation",
    "apex.strategy",
    "apex.streaming",
    "apex.recommendation",
    "apex.api",
    "apex.dashboard",
    "apex.cli",
]


def test_version_is_exposed() -> None:
    assert apex.__version__ == "0.0.1"


@pytest.mark.parametrize("name", LAYER_PACKAGES)
def test_layer_package_imports_and_is_documented(name: str) -> None:
    module = importlib.import_module(name)
    assert module.__doc__, f"{name} must document its responsibility"
