"""The pure reducer."""

from datetime import datetime, timedelta

import pytest

from apex.domain.enums import NominalCompound, PenaltyType, Provider, SessionPhase, TrackStatus
from apex.domain.events import EventEnvelope
from apex.domain.events import payloads as p
from apex.domain.values import Derived, Observed, Unknown
from apex.racestate.reducer import apply
from apex.racestate.state import RaceState, initial_state, state_hash
from tests.unit.racestate.factory import (
    SESSION,
    T0,
    event,
    lap,
    pit,
    race_control,
    stint,
    weather,
)


def run(
    *events: EventEnvelope, drivers: tuple[str, ...] = ("driver_a", "driver_b", "driver_c")
) -> RaceState:
    state = initial_state(SESSION, drivers)
    for item in events:
        state, _ = apply(state, item)
    return state


def s(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def test_order_gaps_and_intervals_at_the_line() -> None:
    state = run(
        lap("driver_a", 1, s(90)),
        lap("driver_b", 1, s(91.5)),
        lap("driver_c", 1, s(95)),
        lap("driver_a", 2, s(180)),
        lap("driver_b", 2, s(180.4)),
    )
    a, b, c = (state.cars[d] for d in ("driver_a", "driver_b", "driver_c"))
    assert [x.order_at_line.value for x in (a, b, c)] == [1, 2, 3]  # type: ignore[union-attr]
    assert isinstance(b.order_at_line, Derived)
    assert b.order_at_line.rule == "order_at_line"
    assert b.gap_to_leader_at_line_ms.value == 400  # type: ignore[union-attr]
    assert b.interval_to_ahead_at_line_ms.value == 400  # type: ignore[union-attr]
    assert c.gap_to_leader_at_line_ms.value == 5000  # type: ignore[union-attr]
    assert c.interval_to_ahead_at_line_ms.value == 3500  # type: ignore[union-attr]
    assert isinstance(a.interval_to_ahead_at_line_ms, Unknown)
    assert state.leader_laps == 2
    assert state.leader_line_times[1] == s(90)
    assert state.seq == 5


def test_lapped_car_counts_laps_down_and_interval_to_the_car_ahead() -> None:
    state = run(
        lap("driver_a", 1, s(90)),
        lap("driver_b", 1, s(100)),
        lap("driver_a", 2, s(180)),
        lap("driver_a", 3, s(270)),
        lap("driver_b", 2, s(275)),
    )
    b = state.cars["driver_b"]
    assert b.laps_down_at_line.value == 1  # type: ignore[union-attr]
    assert b.gap_to_leader_at_line_ms.value == 95_000  # type: ignore[union-attr]
    assert b.interval_to_ahead_at_line_ms.value == 95_000  # type: ignore[union-attr]


def test_lap_values_are_observed_with_provider_and_availability() -> None:
    delayed = lap("driver_a", 1, s(90), 90_123, position=2, delay=timedelta(seconds=3))
    car = run(delayed).cars["driver_a"]
    assert isinstance(car.last_lap_time_ms, Observed)
    assert car.last_lap_time_ms.value == 90_123
    assert car.last_lap_time_ms.source is Provider.OPENF1
    assert car.last_lap_time_ms.as_of_utc == s(93)
    assert car.position.value == 2  # type: ignore[union-attr]


def test_missing_lap_time_stays_unknown_and_unreported_position_unchanged() -> None:
    car = run(lap("driver_a", 1, s(90), None)).cars["driver_a"]
    assert isinstance(car.last_lap_time_ms, Unknown)
    assert car.last_lap_time_ms.reason == "missing_in_source_record"
    assert isinstance(car.position, Unknown)
    assert car.position.reason == "not_yet_available"


def test_second_report_of_a_lap_keeps_the_first() -> None:
    first = lap("driver_a", 1, s(90), 90_000)
    other = lap("driver_a", 1, s(91), 91_000)
    state, _ = apply(run(first), other)
    assert state.cars["driver_a"].line_times[1] == s(90)
    assert state.cars["driver_a"].last_lap_time_ms.value == 90_000  # type: ignore[union-attr]


def test_stints_and_tyre_age() -> None:
    state = run(
        stint("driver_a", 1, 1, s(0), compound=NominalCompound.MEDIUM, age_at_start=3),
        lap("driver_a", 1, s(90)),
        lap("driver_a", 2, s(180)),
    )
    car = state.cars["driver_a"]
    assert car.compound.value is NominalCompound.MEDIUM  # type: ignore[union-attr]
    assert car.tyre_age_laps.value == 5  # type: ignore[union-attr]
    assert isinstance(car.tyre_age_laps, Derived)
    state = run(
        *pit("driver_a", s(178), 22_000, 2),
        stint("driver_a", 2, 3, s(200), compound=NominalCompound.HARD),
        lap("driver_a", 1, s(90)),
        lap("driver_a", 2, s(180)),
        lap("driver_a", 3, s(270)),
    )
    car = state.cars["driver_a"]
    assert car.stint_number.value == 2  # type: ignore[union-attr]
    assert car.tyre_age_laps.value == 1  # type: ignore[union-attr]
    assert car.pit_stops == 1
    assert car.in_pit_lane.value is False  # type: ignore[union-attr]
    assert car.last_pit_lane_ms.value == 22_000  # type: ignore[union-attr]


def test_a_compound_counts_once_a_lap_is_completed_on_it() -> None:
    state = run(
        # A set fitted and replaced before the start was not used.
        stint("driver_a", 1, 1, s(0), compound=NominalCompound.SOFT),
        stint("driver_a", 2, 1, s(10), compound=NominalCompound.INTERMEDIATE),
        lap("driver_a", 1, s(90)),
        stint("driver_a", 3, 2, s(100), compound=NominalCompound.MEDIUM),
        lap("driver_a", 2, s(180)),
        stint("driver_a", 4, 3, s(190), compound=NominalCompound.HARD),
    )
    assert state.cars["driver_a"].compounds_used == (
        NominalCompound.INTERMEDIATE,
        NominalCompound.MEDIUM,
    )
    assert state.cars["driver_b"].compounds_used == ()


def test_a_lap_counts_for_its_stint_whatever_the_event_order() -> None:
    state = run(
        stint("driver_a", 1, 1, s(0), compound=NominalCompound.INTERMEDIATE),
        stint("driver_a", 2, 2, s(89), compound=NominalCompound.MEDIUM),
        lap("driver_a", 1, s(90)),
    )
    car = state.cars["driver_a"]
    assert car.compounds_used == (NominalCompound.INTERMEDIATE,)
    assert car.tyre_history_doubtful, "a change of compound without a stop"


def test_a_new_compound_without_a_stop_makes_the_history_doubtful() -> None:
    state = run(
        stint("driver_a", 1, 1, s(0), compound=NominalCompound.SOFT),
        stint("driver_a", 2, 1, s(10), compound=NominalCompound.MEDIUM),
        lap("driver_a", 1, s(90)),
        *pit("driver_a", s(178), 22_000, 2),
        stint("driver_a", 3, 3, s(200), compound=NominalCompound.HARD),
        lap("driver_a", 2, s(180)),
    )
    assert not state.cars["driver_a"].tyre_history_doubtful, "before the start, or after a stop"
    state = run(
        stint("driver_a", 1, 1, s(0), compound=NominalCompound.SOFT),
        lap("driver_a", 1, s(90)),
        stint("driver_a", 2, 2, s(100), compound=NominalCompound.MEDIUM),
    )
    assert state.cars["driver_a"].tyre_history_doubtful


def test_unknown_tyre_age_at_start_keeps_tyre_age_unknown() -> None:
    state = run(stint("driver_a", 1, 1, s(0), age_at_start=None), lap("driver_a", 1, s(90)))
    assert isinstance(state.cars["driver_a"].tyre_age_laps, Unknown)


def test_race_control_derives_track_status_and_session_phase() -> None:
    state = run(
        race_control(s(0), "SESSION STARTED", category="SessionStatus"),
        race_control(s(10), "SAFETY CAR DEPLOYED", category="SafetyCar"),
    )
    assert state.track_status.value is TrackStatus.SAFETY_CAR  # type: ignore[union-attr]
    assert isinstance(state.track_status, Derived)
    assert state.track_status.rule == "track_status_from_race_control"
    assert state.session_phase.value is SessionPhase.STARTED  # type: ignore[union-attr]
    state, changes = apply(state, race_control(s(20), "RED FLAG", flag="RED", scope="Track"))
    assert "track_status" in changes
    state, changes = apply(state, race_control(s(30), "TRACK CLEAR", flag="CLEAR", scope="Track"))
    assert state.track_status.value is TrackStatus.RED  # type: ignore[union-attr]
    assert changes == ("race_control",)
    assert len(state.race_control) == 4


def test_observed_track_status_event_sets_an_observed_value() -> None:
    payload = p.TrackStatusChanged(status=TrackStatus.VSC, raw_code="6", raw_message=None)
    state = run(event(payload, s(5), endpoint="track_status", provider=Provider.FASTF1))
    assert isinstance(state.track_status, Observed)


def test_weather_penalties_and_retirement() -> None:
    issued = p.PenaltyIssued(
        penalty_type=PenaltyType.TIME, seconds=5, reason="track limits", source_message="x"
    )
    served = p.PenaltyServed(penalty_type=PenaltyType.TIME)
    retired = p.CarRetired(reason="engine")
    state = run(
        weather(s(60), air_temp_c=27.5),
        event(issued, s(100), endpoint="race_control", driver="driver_b"),
        event(served, s(200), endpoint="race_control", driver="driver_b"),
        event(retired, s(300), endpoint="results", driver="driver_c"),
    )
    assert state.weather.air_temp_c.value == 27.5  # type: ignore[union-attr]
    (penalty,) = state.cars["driver_b"].penalties
    assert penalty.served_utc == s(200)
    assert state.cars["driver_c"].retired_utc == s(300)
    assert state.cars["driver_c"].retirement_reason == "engine"


def test_car_not_in_entry_list_is_added_and_stream_freshness_tracked() -> None:
    state = run(lap("driver_z", 1, s(90)), drivers=())
    assert "driver_z" in state.cars
    assert state.stream_last_seen == {"openf1/laps": s(90)}
    assert state.as_of_utc == s(90)


def test_event_of_another_session_is_rejected() -> None:
    other = initial_state("2024-02-R")
    with pytest.raises(ValueError, match="2024-01-R"):
        apply(other, lap("driver_a", 1, s(90)))


def test_same_events_same_hash_and_input_state_unchanged() -> None:
    start = initial_state(SESSION, ["driver_a"])
    before = state_hash(start)
    one, _ = apply(start, lap("driver_a", 1, s(90)))
    two, _ = apply(start, lap("driver_a", 1, s(90)))
    assert state_hash(start) == before
    assert state_hash(one) == state_hash(two) != before
