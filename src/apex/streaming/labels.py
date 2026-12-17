"""Works out the label of data from a run (decision U1).

The label comes from what is stored about the run and from the clock, never from whoever asks.
Delayed or old data can therefore not be shown as live.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Literal

from apex.domain.enums import EventMode
from apex.domain.labels import DataLabel, LabelKind

LIVE_WITHIN = timedelta(seconds=90)
"""Weather comes once a minute, so a working feed is never silent for longer."""
ALIVE_WITHIN = timedelta(seconds=10)
"""A run that has given no sign of life for this long has died."""

type RunState = Literal["running", "completed", "stopped", "interrupted", "failed"]


def run_state(run: Mapping[str, Any], now: datetime) -> RunState:
    """Whether a stored run is going on, and how it ended otherwise.

    Args:
        run: A row of ``live.live_run`` with ``alive_at`` of its board (or ``None``).
        now: The time.
    """
    if run["finished_at"] is not None:
        ended: RunState = run["stats"].get("ended", "completed")
        return ended
    alive = run["alive_at"]
    return "running" if alive is not None and now - alive <= ALIVE_WITHIN else "interrupted"


def _label(kind: LabelKind, text: str, as_of: datetime | None, now: datetime) -> DataLabel:
    age = None if as_of is None else max(0.0, (now - as_of).total_seconds())
    return DataLabel(kind=kind, text=text, as_of=as_of, age_s=age)


def label_of_run(run: Mapping[str, Any], as_of: datetime | None, now: datetime) -> DataLabel:
    """The label of data from a stored run.

    Args:
        run: As for :func:`run_state`.
        as_of: The moment in the race the data describes.
        now: The time.
    """
    mode = EventMode(run["mode"])
    if mode is EventMode.REPLAY:
        return _label(LabelKind.REPLAY, "a past race played back, not live", as_of, now)
    if mode is EventMode.SIMULATED:
        text = "a past race sent as if it were live, not live"
        if run["faults"]:
            text += f"; faults on purpose: {run['faults']}"
        return _label(LabelKind.SIMULATED, text, as_of, now)
    if run_state(run, now) != "running":
        return _label(LabelKind.HISTORICAL, "a live run that has ended", as_of, now)
    last = run["stats"].get("last_message_utc")
    heard = None if last is None else datetime.fromisoformat(last)
    if heard is None or now - heard > LIVE_WITHIN:
        since = "yet" if heard is None else f"since {heard:%H:%M:%S} UTC"
        return _label(LabelKind.DELAYED, f"live run without a message {since}", as_of, now)
    return _label(LabelKind.LIVE, "OpenF1 live feed", as_of, now)


def historical(text: str, now: datetime, as_of: datetime | None = None) -> DataLabel:
    """The label of stored data that belongs to no run."""
    return _label(LabelKind.HISTORICAL, text, as_of, now)


def system(text: str = "about APEX itself, no race data") -> DataLabel:
    """The label of what is not race data."""
    return DataLabel(kind=LabelKind.SYSTEM, text=text)


__all__ = [
    "ALIVE_WITHIN",
    "LIVE_WITHIN",
    "RunState",
    "historical",
    "label_of_run",
    "run_state",
    "system",
]
