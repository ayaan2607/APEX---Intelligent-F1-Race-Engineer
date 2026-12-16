"""The adviser on a synthetic race, with the decision itself replaced."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from apex.domain.enums import EventMode, NominalCompound
from apex.domain.events import EventEnvelope
from apex.intelligence.competitor_runs import Rivals
from apex.recommendation import adviser as module
from apex.recommendation.adviser import Adviser, latest_rows
from apex.recommendation.record import REQUIRED, Recommendation
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.optimiser import Decision, Optimiser
from apex.strategy.standings import Standings
from apex.strategy.team import TeamDecision, TeamOptimiser
from tests.unit.features.test_feed import LAPS, crossing, feed_until
from tests.unit.racestate.factory import pit, race_control, stint, synthetic_race
from tests.unit.strategy.test_optimiser import CONFIG as SINGLE
from tests.unit.strategy.test_optimiser import setup
from tests.unit.strategy.test_team import CONFIG
from tests.unit.strategy.test_team import setup as team_setup

LAP = 7
DRIVER = "driver_b"


@pytest.fixture
def adviser(monkeypatch: pytest.MonkeyPatch) -> Adviser:
    def decide(
        ctx: Any, snapshot: RaceSnapshot, laps: Any, driver: str, config: Any, **more: Any
    ) -> Decision:
        optimiser = Optimiser(setup(), "d2", SINGLE, more["check"])
        decision = optimiser.decide(False, sensitivity=False, previous=more["previous"])
        return replace(decision, driver_id=driver, lap=snapshot.lap)

    def decide_team(ctx: Any, snapshot: RaceSnapshot, *_: Any, **more: Any) -> TeamDecision:
        decision = TeamOptimiser(team_setup(), ("d2", "d3"), CONFIG).decide((False, False), False)
        return replace(decision, drivers=("driver_a", "driver_b"), lap=snapshot.lap)

    monkeypatch.setattr(module, "decide_at", decide)
    monkeypatch.setattr(module, "decide_team_at", decide_team)
    monkeypatch.setattr(module, "rivals_at", lambda *_: Rivals([], {DRIVER: 5}))
    window = SimpleNamespace(seasons=(2023,))
    context: Any = SimpleNamespace(window=window, versions={"stop_policy": "v1"})
    return Adviser(context, context, LAPS, 5.0, Standings({}, {}, 0), EventMode.REPLAY, CONFIG)


def advise(adviser: Adviser, events: list[EventEnvelope], driver: str = DRIVER) -> Recommendation:
    now = crossing(events, driver, LAP)
    return adviser.car(feed_until(events, now), driver, now, ("lap completed",))


def race(seed: int = 1) -> list[EventEnvelope]:
    return synthetic_race(seed=seed, laps=LAPS)


def test_advice_is_complete_and_reproducible(adviser: Adviser) -> None:
    found = advise(adviser, race())
    assert (found.status, found.lap, found.mode) == ("issued", LAP, EventMode.REPLAY)
    for name in REQUIRED:
        assert getattr(found, name) or found.unknown[name]
    assert found.assumptions["pit_records"] == "observed"
    assert found.versions["models"] == {"stop_policy": "v1"}
    assert advise(adviser, race()).content_sha256() == found.content_sha256()


def test_later_events_do_not_change_advice(adviser: Adviser) -> None:
    events = race()
    now = crossing(events, DRIVER, LAP)
    short = [e for e in events if e.available_at_utc <= now]
    assert advise(adviser, short).content_sha256() == advise(adviser, events).content_sha256()


def test_advice_is_withheld_with_a_reason(adviser: Adviser) -> None:
    events = race()
    before = crossing(events, DRIVER, LAP - 1)
    just_now = crossing(events, DRIVER, LAP) - timedelta(seconds=1)
    red = race_control(just_now, "RED FLAG", flag="RED", scope="Track")
    wet = stint("driver_c", 3, LAP, before, compound=NominalCompound.WET)
    entry = pit(DRIVER, before, 600_000, LAP)[0]
    for extra, reason in ((red, "red flag"), (wet, "wet-weather"), (entry, "pit lane")):
        found = advise(adviser, [*events, extra])
        assert found.status == "withheld"
        assert reason in str(found.withheld_reason)
        assert found.action is None
        assert found.unknown["action"] == f"no advice: {found.withheld_reason}"
    late = crossing(events, DRIVER, LAPS - 1)
    found = adviser.car(feed_until(events, late), DRIVER, late, ("lap completed",))
    assert found.withheld_reason == "no lap left to stop on"


def test_a_team_is_advised_from_its_first_car(adviser: Adviser) -> None:
    events = race()
    drivers = ("driver_a", "driver_b")
    lead = min(drivers, key=lambda d: crossing(events, d, LAP))
    now = crossing(events, lead, LAP)
    feed = feed_until(events, now)
    found = adviser.team(feed, "team_x", drivers, lead, now, ("lap completed",))
    assert found.status == "issued"
    assert found.drivers[0] == lead
    assert found.race_state["championship"]["races"] == 0
    assert found.assumptions["double_stop_s"] == 5.0
    assert found.versions["team_optimiser"] == 2


def test_every_car_has_a_row_at_the_lap_of_the_picture(adviser: Adviser) -> None:
    events = race()
    lead = min((f"driver_{c}" for c in "abcd"), key=lambda d: crossing(events, d, LAP))
    now = crossing(events, lead, LAP)
    picture = adviser.picture(feed_until(events, now), lead, now)
    rows = latest_rows(picture)
    at = rows.filter(rows["lap"] == LAP + 1)
    assert sorted(at["driver_id"]) == sorted(c.driver_id for c in picture.snapshot.cars)
