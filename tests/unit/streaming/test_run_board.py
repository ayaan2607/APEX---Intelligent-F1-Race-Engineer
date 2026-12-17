"""The picture of a race shows what is known, and says what is not."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from apex.features.feed import RaceFeed
from apex.features.laps import pit_source_of
from apex.streaming.advised_replay import AdviceListener, Subject
from apex.streaming.race_replay import RaceReplay
from apex.streaming.run_board import build_board
from tests.fakes.advice import FakeAdviser
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS
from tests.unit.streaming.test_race_replay import EVENTS

RUN = UUID(int=1)
PLAYBACK = {"status": "paused", "speed": 1.0, "can_pause": True, "can_move": True}


def board(feed: RaceFeed, listener: Any = None) -> dict[str, Any]:
    return build_board(feed, listener, RUN, now=None, playback=PLAYBACK, problems=[])


def test_the_order_and_the_advice_in_force_are_shown() -> None:
    adviser: Any = FakeAdviser(LAPS)
    listener = AdviceListener(adviser, [Subject(("driver_b",))], lambda _: None)
    replay = RaceReplay(EVENTS, CONTEXT, DRIVERS, listener)
    replay.seek_lap(5)
    shown = board(replay.feed, listener)
    assert shown["lap"] == 5
    positions = [c["position"] for c in shown["cars"] if c["position"] is not None]
    assert positions == sorted(positions)
    assert {c["driver_id"] for c in shown["cars"]} == set(DRIVERS)
    assert [a["drivers"] for a in shown["advice"]] == [["driver_b"]]
    json.dumps(shown)


def test_what_is_unknown_stays_unknown() -> None:
    shown = board(RaceFeed(CONTEXT, DRIVERS, pit_source_of(EVENTS)))
    assert shown["total_laps"] is None
    assert shown["advice"] == []
    for car in shown["cars"]:
        assert car["position"] is None
        assert car["compound"] is None
        assert car["unknown"]["position"]
