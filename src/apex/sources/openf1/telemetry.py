"""OpenF1 telemetry (``car_data`` and ``location``): download windows and parsing.

A whole-session request for one driver can take minutes and was seen cut off by the
server while still answering HTTP 200 (checked 2026-12-14), so telemetry is fetched
for **all drivers in fixed time windows** (5 minutes, about 3.7 MB of car data for a
full field). Windows are half-open ``[start, end)``; OpenF1 applies ``date>=`` and
``date<`` that way (checked on an exact sample timestamp), so no sample can fall in
two windows.

OpenF1 rejects the comparison operators when they are percent-encoded as parameters
(HTTP 500), so the request is written as a literal path by :func:`request_path`. The
cache key keeps readable parameters (``session_key``, ``date_from``, ``date_to``).

Every response is checked before it is cached (:func:`parse_window`): a JSON list of
objects (or OpenF1's "no results" 404), every row from the requested session, with a
timestamp inside the window and integer values. A response that fails is never
stored, so a truncated download cannot enter the cache.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from apex.domain.enums import TelemetryKind
from apex.sources.http import RawResponse
from apex.sources.openf1.client import NO_RESULTS

WINDOW = timedelta(minutes=5)
"""Length of one download window."""
LEAD = timedelta(minutes=90)
"""Telemetry starts before a session (cars leave the garage up to an hour before a
race start); windows begin this long before OpenF1's ``date_start``."""
TRAIL = timedelta(minutes=30)
"""Windows end this long after OpenF1's ``date_end``."""

VALUE_FIELDS: dict[TelemetryKind, tuple[str, ...]] = {
    TelemetryKind.CAR_DATA: ("speed", "rpm", "n_gear", "throttle", "brake", "drs"),
    TelemetryKind.LOCATION: ("x", "y", "z"),
}
"""Measured fields per stream, stored exactly as given."""


DATE_TYPE = pl.Datetime("us", "UTC")


def frame_schema(kind: TelemetryKind) -> dict[str, pl.DataType]:
    """Column types of a parsed window (before driver ids are added).

    Values are 32-bit integers whatever their expected range, so an out-of-range
    source value is kept and reported rather than failing to fit.
    """
    return {
        "driver_number": pl.Int32(),
        "date": DATE_TYPE,
        **{name: pl.Int32() for name in VALUE_FIELDS[kind]},
    }


@dataclass(frozen=True)
class Window:
    """A half-open time window ``[start, end)`` in UTC."""

    start: datetime
    end: datetime

    def params(self, session_key: int) -> dict[str, str]:
        """Cache-key parameters for this window of one session."""
        return {
            "session_key": str(session_key),
            "date_from": _stamp(self.start),
            "date_to": _stamp(self.end),
        }


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")


def _floor(moment: datetime) -> datetime:
    step = int(WINDOW.total_seconds())
    seconds = int(moment.timestamp())
    return datetime.fromtimestamp(seconds - seconds % step, UTC)


def plan_windows(date_start: datetime, date_end: datetime) -> list[Window]:
    """Windows covering ``date_start - LEAD`` to ``date_end + TRAIL``.

    Boundaries are aligned to whole windows, so the same session always gives the
    same windows (and therefore the same cache keys).

    Raises:
        ValueError: If the session ends before it starts.
    """
    if date_end < date_start:
        raise ValueError(f"session ends {date_end} before it starts {date_start}")
    start = _floor(date_start - LEAD)
    stop = date_end + TRAIL
    windows = []
    while start < stop:
        windows.append(Window(start, start + WINDOW))
        start += WINDOW
    return windows


def request_path(endpoint: str, params: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Turn cache-key parameters into the literal request OpenF1 understands.

    Returns:
        ``(path with query string, {})``.
    """
    if "date_from" not in params:
        return endpoint, params
    query = (
        f"session_key={params['session_key']}&date>={params['date_from']}&date<{params['date_to']}"
    )
    return f"{endpoint}?{query}", {}


def _window_of(params: dict[str, str]) -> tuple[int, Window]:
    start = datetime.fromisoformat(params["date_from"]).replace(tzinfo=UTC)
    end = datetime.fromisoformat(params["date_to"]).replace(tzinfo=UTC)
    return int(params["session_key"]), Window(start, end)


def _records(response: RawResponse) -> list[dict[str, Any]]:
    try:
        body = json.loads(response.content)
    except ValueError as exc:
        raise ValueError("body is not complete JSON (truncated?)") from exc
    if response.status == 404:
        if isinstance(body, dict) and body.get("detail") == NO_RESULTS:
            return []
        raise ValueError(f"unexpected 404 body {body!r:.200}")
    if not isinstance(body, list) or not all(isinstance(item, dict) for item in body):
        raise ValueError("expected a JSON list of objects")
    return body


def _integer(record: dict[str, Any], name: str) -> int | None:
    value = record.get(name)
    if value is None or (isinstance(value, int) and not isinstance(value, bool)):
        return value
    raise ValueError(f"{name}={value!r} is not an integer")


def parse_window(
    kind: TelemetryKind, params: dict[str, str], response: RawResponse
) -> pl.DataFrame:
    """Check a window response and return its rows as a typed frame.

    Args:
        kind: Telemetry stream.
        params: Cache-key parameters of the window (see :meth:`Window.params`).
        response: The response.

    Returns:
        One row per record, in response order, with :func:`frame_schema` columns.

    Raises:
        ValueError: If the response is not a complete, consistent answer for the
            window. The message says which check failed.
    """
    session_key, window = _window_of(params)
    fields = VALUE_FIELDS[kind]
    numbers: list[int] = []
    dates: list[datetime] = []
    values: dict[str, list[int | None]] = {name: [] for name in fields}
    for index, record in enumerate(_records(response)):
        if record.get("session_key") != session_key:
            raise ValueError(f"row {index}: session_key {record.get('session_key')!r}")
        number = _integer(record, "driver_number")
        if number is None:
            raise ValueError(f"row {index}: driver_number missing")
        try:
            moment = datetime.fromisoformat(str(record["date"]))
        except (KeyError, ValueError) as exc:
            raise ValueError(f"row {index}: date {record.get('date')!r} unreadable") from exc
        if moment.tzinfo is None:
            raise ValueError(f"row {index}: date {record['date']!r} has no UTC offset")
        if not window.start <= moment < window.end:
            raise ValueError(f"row {index}: date {record['date']} outside the window")
        numbers.append(number)
        dates.append(moment)
        for name in fields:
            values[name].append(_integer(record, name))
    columns: dict[str, list[int | None]] = {"driver_number": list(numbers), **values}
    for name, column in columns.items():
        if any(v is not None and not -(2**31) <= v < 2**31 for v in column):
            raise ValueError(f"{name} has a value outside the 32-bit range")
    return pl.DataFrame(
        {"driver_number": numbers, "date": dates, **values},
        schema=frame_schema(kind),
    )


__all__ = [
    "LEAD",
    "TRAIL",
    "VALUE_FIELDS",
    "WINDOW",
    "Window",
    "frame_schema",
    "parse_window",
    "plan_windows",
    "request_path",
]
