"""Checking stored advice afterwards, and the plans of a what-if."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import uuid4

import polars as pl
import pytest

from apex.ghost.scenario import check_plan
from apex.recommendation.audit import check_inputs, check_outcome, summarise
from apex.recommendation.what_if import RULE_WARNING, parse_plan
from apex.storage.repositories.event_log import events_sha256
from tests.unit.features.test_feed import CONTEXT, DRIVERS, LAPS, crossing, feed_until
from tests.unit.racestate.factory import lap, synthetic_race, weather
from tests.unit.strategy.test_optimiser import snapshot


def test_inputs_are_unchanged_changed_or_incomplete() -> None:
    events = synthetic_race(seed=1, laps=LAPS)
    moments = [crossing(events, "driver_a", n) for n in (4, 8)]
    records = []
    for moment in moments:
        engine = feed_until(events, moment).engine
        known = {
            "state_hash": engine.state_hash(),
            "inputs_sha256": events_sha256(engine.history),
        }
        records.append({"recommendation_id": uuid4(), "moment_utc": moment, **known})
    same = check_inputs(records, events, CONTEXT, DRIVERS)
    assert [f.result for f in same] == ["unchanged", "unchanged"]

    when = crossing(events, "driver_a", 6)
    corrected = [
        lap("driver_a", 6, when, 91_234)
        if e.driver_id == "driver_a" and e.lap == 6 and e.event_type.value == "lap_completed"
        else e
        for e in events
    ]
    changed = check_inputs(records, corrected, CONTEXT, DRIVERS)
    assert [f.result for f in changed] == ["unchanged", "changed"]
    assert not changed[1].detail["same_events"]

    late = weather(moments[0] - timedelta(seconds=5))
    late = late.model_copy(update={"available_at_utc": moments[0] + timedelta(seconds=5)})
    incomplete = check_inputs(records[:1], [*events, late], CONTEXT, DRIVERS)
    assert incomplete[0].result == "incomplete"
    assert incomplete[0].detail["reported_later"][0]["event"] == "weather_observed"


def rows(stop: int, compound: str = "hard") -> pl.DataFrame:
    """One car on laps 11 to 30, stopping on ``stop``."""
    return pl.DataFrame(
        {
            "driver_id": ["a"] * 20,
            "lap": list(range(11, 31)),
            "label_is_pit_in_lap": [n == stop for n in range(11, 31)],
            "compound": ["medium" if n < stop + 2 else compound for n in range(11, 31)],
        }
    )


def advice(plan: list[Any], lap_: int = 15, status: str = "issued") -> dict[str, Any]:
    return {
        "recommendation_id": uuid4(),
        "status": status,
        "lap": lap_,
        "driver_1_id": "a",
        "driver_2_id": None,
        "alternatives": [{"plan": [plan], "detail": {}}] if status == "issued" else [],
    }


@pytest.mark.parametrize(
    ("plan", "stop", "compound", "result"),
    [
        ([[16, "hard"]], 16, "hard", "same"),
        ([[16, "hard"]], 16, "soft", "different"),
        ([[16, "hard"]], 20, "hard", "different"),
        ([[22, "hard"]], 20, "hard", "same"),
        ([], 16, "hard", "different"),
    ],
)
def test_the_outcome_compares_the_next_lap(
    plan: list[Any], stop: int, compound: str, result: str
) -> None:
    found = check_outcome([advice(plan)], rows(stop, compound), {"a": {"position": 3}})[0]
    assert found.result == result
    car = found.detail["cars"][0]
    assert car["actual_next_stop"] == {"lap": stop, "compound": compound}
    assert car["actual_result"] == {"position": 3}


def test_nothing_is_compared_without_advice_or_without_a_further_lap() -> None:
    found = check_outcome([advice([], status="withheld"), advice([], lap_=30)], rows(16), {})
    assert [f.result for f in found] == ["not_comparable", "not_comparable"]
    assert summarise(found) == {"outcome": {"not_comparable": 2}}


def test_plans_are_read_and_checked_as_ghost_plans() -> None:
    """The replay what-if reads and checks plans with the ghost code (Milestone 31)."""
    assert parse_plan("25:hard, 41:Soft") == ((25, "hard"), (41, "soft"))
    assert parse_plan("none") == ()
    for bad in ("25", "x:hard", "25:wet"):
        with pytest.raises(ValueError, match="not a stop"):
            parse_plan(bad)
    race = snapshot(lap=20)
    assert check_plan(((21, "hard"), (40, "soft")), race, "a").plan == ((21, "hard"), (40, "soft"))
    for plan in (((20, "hard"),), ((60, "hard"),), ((30, "hard"), (30, "soft"))):
        with pytest.raises(ValueError, match="stops must be"):
            check_plan(plan, race, "a")
    with pytest.raises(ValueError, match="at most 3"):
        check_plan(((21, "hard"), (30, "soft"), (40, "soft"), (50, "hard")), race, "a")
    rule = check_plan(((30, "hard"),), race, "d").warnings
    assert any(w.startswith(RULE_WARNING) for w in rule)
