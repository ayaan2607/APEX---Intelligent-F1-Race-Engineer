"""Recording of everything a live session received, and reading it back (decision L6).

One compressed file per run: a header line, then one JSON line per input with the time it
was received. Played back through :class:`~apex.streaming.live_session.LiveSession`, the
inputs at the same times give the same race state and the same advice.

Recordings contain provider data. They are written below the data directory, which is not
under version control, and never contain credentials: the connection does not pass them on.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Self

from apex.ingestion.live_events import Message, Snapshot
from apex.streaming.live_session import FetchFailed, Input, LinkChange

FORMAT = 1
_FLUSH_EVERY = 200


@dataclass(frozen=True)
class Header:
    """What is needed to play a recording back.

    Attributes:
        session_id, session_key: The session, for APEX and for OpenF1.
        mode: How it was received: ``live`` or ``simulated``.
        drivers: Race number -> driver.
        teams: Driver -> team.
        circuit_id: Circuit.
        scheduled_start: Scheduled start of the session, if known.
        started: When the recording began.
        code_version: APEX version that recorded it.
        faults: Faults simulated, if any.
    """

    session_id: str
    session_key: int
    mode: str
    drivers: dict[int, str]
    teams: dict[str, str]
    circuit_id: str
    scheduled_start: datetime | None
    started: datetime
    code_version: str
    faults: str | None = None


def _plain(item: Input) -> dict[str, Any]:
    if isinstance(item, Message):
        return {"kind": "message", "topic": item.topic, "record": dict(item.record)}
    if isinstance(item, Snapshot):
        return {
            "kind": "snapshot",
            "topic": item.topic,
            "after_id": item.after_id,
            "records": [dict(r) for r in item.records],
        }
    if isinstance(item, LinkChange):
        return {"kind": "link", **asdict(item)}
    return {"kind": "failed", **asdict(item)}


def _input(line: dict[str, Any]) -> Input:
    kind = line["kind"]
    if kind == "message":
        return Message(line["topic"], line["record"])
    if kind == "snapshot":
        return Snapshot(line["topic"], tuple(line["records"]), line["after_id"])
    if kind == "link":
        return LinkChange(line["up"], line["reason"])
    if kind == "failed":
        return FetchFailed(line["topic"], line["reason"])
    raise ValueError(f"unknown input {kind!r}")


class Recorder:
    """Writes a recording. Use as a context manager."""

    def __init__(self, path: Path, header: Header) -> None:
        """Create the file.

        Raises:
            FileExistsError: rather than overwriting a recording.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.inputs = path, 0
        self._file = gzip.open(path, "xt", encoding="utf-8", newline="\n")  # noqa: SIM115
        self._write({"format": FORMAT, **asdict(header)})

    def __enter__(self) -> Self:
        """Start recording."""
        return self

    def __exit__(self, *error: object) -> None:
        """Finish the file."""
        self._file.close()

    def __call__(self, at: datetime, item: Input) -> None:
        """Write one input."""
        self._write({"at": at, **_plain(item)})
        self.inputs += 1
        if self.inputs % _FLUSH_EVERY == 0:  # a crash loses little
            self._file.flush()

    def _write(self, line: dict[str, Any]) -> None:
        text = json.dumps(line, separators=(",", ":"), default=_text)
        self._file.write(text + "\n")


def _text(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"cannot record {type(value).__name__}")


def read_header(path: Path) -> Header:
    """The header of a recording.

    Raises:
        ValueError: if the file is not a recording of a known format.
    """
    with gzip.open(path, "rt", encoding="utf-8") as file:
        line = json.loads(file.readline() or "{}")
    if line.pop("format", None) != FORMAT:
        raise ValueError(f"{path} is not a recording of format {FORMAT}")
    start = line["scheduled_start"]
    return Header(
        **{
            **line,
            "drivers": {int(k): v for k, v in line["drivers"].items()},
            "scheduled_start": datetime.fromisoformat(start) if start else None,
            "started": datetime.fromisoformat(line["started"]),
        }
    )


def read_inputs(path: Path) -> Iterator[tuple[datetime, Input]]:
    """The inputs of a recording, in order; a file cut off by a crash ends early."""
    with gzip.open(path, "rt", encoding="utf-8") as file:
        file.readline()
        while True:
            try:
                text = file.readline()
                if not text:
                    return
                line = json.loads(text)
            except (EOFError, json.JSONDecodeError):
                return
            yield datetime.fromisoformat(line["at"]), _input(line)


__all__ = ["Header", "Recorder", "read_header", "read_inputs"]
