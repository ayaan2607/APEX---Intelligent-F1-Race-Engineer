"""What the evaluation of live advice measures, and when a target counts as met."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from apex.domain.events import EventType
from apex.streaming.strategy_eval import partway, summarise
from tests.unit.racestate.factory import T0


def event(kind: EventType, minute: int) -> Any:
    return SimpleNamespace(event_type=kind, available_at_utc=T0 + timedelta(minutes=minute))


def test_the_stretch_is_counted_from_the_first_lap_not_from_the_first_record() -> None:
    early = event(EventType.WEATHER_OBSERVED, -60)
    laps = [event(EventType.LAP_COMPLETED, m) for m in (2, 4, 102)]
    assert partway([early, *laps], 0.3) == T0 + timedelta(minutes=32)
    with pytest.raises(LookupError, match="no completed laps"):
        partway([early], 0.3)


def real_time(behind: float, took: list[float]) -> dict[str, Any]:
    return {"kind": "real time", "team": None, "behind_s": behind, "took": took, "waits": took}


def test_keeping_up_counts_only_while_something_is_calculated() -> None:
    busy, idle, slow = real_time(0.1, [2.0]), real_time(0.0, []), real_time(1.2, [2.0])
    assert summarise([busy])["behind"]["met"]
    assert not summarise([busy, idle])["behind"]["met"]
    assert not summarise([slow])["behind"]["met"]
