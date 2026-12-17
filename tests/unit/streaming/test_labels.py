"""A label comes from what happened, so nothing but a working live feed can be LIVE."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from apex.domain.labels import LabelKind
from apex.streaming.labels import ALIVE_WITHIN, LIVE_WITHIN, label_of_run, run_state

NOW = datetime(2027, 3, 7, 15, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def run(mode: str = "live", heard: datetime | None = NOW, **changes: Any) -> dict[str, Any]:
    stats = {} if heard is None else {"last_message_utc": heard.isoformat()}
    row = {"mode": mode, "faults": None, "finished_at": None, "alive_at": NOW, "stats": stats}
    return {**row, **changes}


@pytest.mark.parametrize(
    ("row", "kind"),
    [
        (run(), LabelKind.LIVE),
        (run(heard=NOW - LIVE_WITHIN), LabelKind.LIVE),
        (run(heard=NOW - LIVE_WITHIN - SECOND), LabelKind.DELAYED),
        (run(heard=None), LabelKind.DELAYED),
        (run(alive_at=NOW - ALIVE_WITHIN - SECOND), LabelKind.HISTORICAL),
        (run(alive_at=None), LabelKind.HISTORICAL),
        (run(finished_at=NOW), LabelKind.HISTORICAL),
        (run("replay"), LabelKind.REPLAY),
        (run("simulated"), LabelKind.SIMULATED),
        (run("replay", finished_at=NOW), LabelKind.REPLAY),
    ],
)
def test_only_a_working_live_feed_is_live(row: dict[str, Any], kind: LabelKind) -> None:
    assert label_of_run(row, NOW, NOW).kind is kind


def test_the_age_is_that_of_the_data() -> None:
    old = NOW - timedelta(days=700)
    label = label_of_run(run("replay"), old, NOW)
    assert (label.as_of, label.age_s) == (old, 700 * 86_400)
    assert label_of_run(run(), None, NOW).age_s is None
    assert label_of_run(run(), NOW + SECOND, NOW).age_s == 0


def test_faults_made_on_purpose_are_named() -> None:
    assert "lost, seed 1" in label_of_run(run("simulated", faults="lost, seed 1"), NOW, NOW).text


def test_how_a_run_stands() -> None:
    assert run_state(run(), NOW) == "running"
    assert run_state(run(alive_at=NOW - ALIVE_WITHIN - SECOND), NOW) == "interrupted"
    assert run_state(run(finished_at=NOW), NOW) == "completed"
    assert run_state(run(finished_at=NOW, stats={"ended": "stopped"}), NOW) == "stopped"
