"""UTC time handling.

APEX stores and compares every instant in UTC. Naive datetimes are rejected rather
than assumed to be UTC, because guessing a timezone silently corrupts ordering.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` converted to UTC.

    Args:
        value: A timezone-aware datetime.

    Returns:
        The same instant with ``tzinfo=UTC``.

    Raises:
        ValueError: If ``value`` is naive (has no UTC offset).
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"naive datetime {value.isoformat()} is not allowed; attach a timezone")
    return value.astimezone(UTC)


def format_utc(value: datetime) -> str:
    """Format an aware datetime as canonical ISO 8601 UTC with microseconds and ``Z``.

    Two datetimes describing the same instant always format identically.

    Args:
        value: A timezone-aware datetime.

    Returns:
        A string such as ``2024-09-01T13:00:00.000000Z``.
    """
    return ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


UtcDatetime = Annotated[AwareDatetime, AfterValidator(ensure_utc)]
"""Pydantic field type: rejects naive datetimes and normalises aware ones to UTC."""
