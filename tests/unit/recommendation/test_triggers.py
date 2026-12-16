"""When advice is recalculated."""

from __future__ import annotations

from datetime import timedelta

from apex.domain.enums import PenaltyType
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.racestate import apply, initial_state
from apex.racestate.state import RaceState
from apex.recommendation.triggers import LAP, WAIT, Watcher, condition, running_order
from tests.unit.racestate.factory import SESSION, T0, event, lap, pit

NAMES = [f"d{k}" for k in range(6)]


def race() -> tuple[RaceState, list[EventEnvelope]]:
    """Six cars, one second apart, after one lap."""
    events = [lap(d, 1, T0 + timedelta(seconds=90 + k)) for k, d in enumerate(NAMES)]
    state = initial_state(SESSION, NAMES)
    for e in events:
        state, _ = apply(state, e)
    return state, events


def watcher(*drivers: str) -> tuple[Watcher, RaceState]:
    state, events = race()
    found = Watcher(drivers)
    assert found.observe(state, "green", events, T0)
    assert found.take(completed=True) == (LAP,)
    return found, state


def entry(driver: str) -> EventEnvelope:
    return pit(driver, T0 + timedelta(seconds=150), 22_000, 2)[0]


def test_the_running_order_follows_laps_and_then_time() -> None:
    state, _ = race()
    assert running_order(state) == NAMES
    state, _ = apply(state, lap("d3", 2, T0 + timedelta(seconds=180)))
    assert running_order(state)[0] == "d3"


def test_only_nearby_stops_count_and_bursts_are_answered_once() -> None:
    found, state = watcher("d1")
    later = T0 + timedelta(seconds=150)
    assert not found.observe(state, "green", [entry("d5")], later)
    assert found.due is None
    found.observe(state, "green", [entry("d2")], later)
    found.observe(state, "safety_car", [], later + timedelta(seconds=1))
    assert found.due == later + WAIT
    assert found.take(completed=False) == ("d2 entered the pits", "safety car")
    assert found.due is None
    assert found.pending == []


def test_our_own_stop_is_no_trigger_but_a_penalty_is() -> None:
    found, state = watcher("d1")
    found.observe(state, "green", [entry("d1")], T0)
    assert found.due is None
    penalty = event(
        p.PenaltyIssued(penalty_type=PenaltyType.TIME, seconds=5, reason="X", source_message="M"),
        T0,
        endpoint="race_control",
        driver="d1",
    )
    found.observe(state, "green", [penalty], T0)
    assert found.take(completed=False) == ("penalty for d1",)


def test_yellow_flags_are_not_a_change_and_green_after_a_safety_car_is() -> None:
    assert condition("yellow") == condition("unknown") == "green"
    found, state = watcher("d1")
    found.observe(state, "yellow", [], T0)
    assert found.due is None
    found.observe(state, "vsc", [], T0)
    found.observe(state, "vsc_ending", [], T0)
    assert found.take(completed=False) == ("VSC",)
    found.observe(state, "green", [], T0)
    assert found.take(completed=False) == ("green after VSC",)


def test_a_team_is_advised_when_its_first_car_completes_the_lap() -> None:
    found, state = watcher("d3", "d4")
    at = T0 + timedelta(seconds=180)
    assert found.observe(state, "green", [lap("d4", 2, at)], at)
    assert (found.lap, found.lead) == (2, "d4")
    assert not found.observe(state, "green", [lap("d3", 2, at)], at)


def test_nothing_waits_before_the_first_lap() -> None:
    state, _ = race()
    found = Watcher(("d1",))
    found.observe(state, "safety_car", [], T0)
    assert found.due is None
