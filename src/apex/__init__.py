"""APEX - Intelligent F1 Race Engineer."""

from importlib.metadata import version as _version

__version__: str = _version("apex")

__all__ = ["__version__"]
