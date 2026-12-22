"""The pure race-state reducer: ``apply(state, event) -> (state', changes)``.

``apply`` has no side effects and reads no clock, so the same events applied in the
same order always give the same states. Ordering, deduplication and late events are
handled by :mod:`apex.racestate.engine`; the reducer applies whatever it is given.

``changes`` lists the paths of the fields the event changed (for example
``cars.max_verstappen.tyre_age_laps``), for signal detection and debugging.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from apex.domain.enums import (
    NominalCompound,
    Provider,
    SessionPhase,
    TrackStatus,
    UnknownReason,
)
from apex.domain.events import EventEnvelope, EventType
from apex.domain.events import payloads as p
from apex.domain.values import Derived, Observed, Unknown
from apex.racestate import derive
from apex.racestate.state import (
    NOT_YET,
    CarState,
    DataGap,
    PenaltyRecord,
    RaceControlEntry,
    RaceState,
    latest_time,
)

type Changes = tuple[str, ...]
type Handler = Callable[[RaceState, EventEnvelope], tuple[RaceState, Changes]]

NO_CAR_AHEAD = Unknown(reason=UnknownReason.NOT_OBSERVABLE, detail="no car ahead")


def apply(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    """Apply one event to a state.

    Args:
        state: State before the event.
        event: Event of the same session.

    Returns:
        The new state (``seq`` one higher) and the changed field paths.

    Raises:
        ValueError: If the event belongs to another session.
    """
    if event.session_id != state.session_id:
        raise ValueError(f"event of {event.session_id} applied to {state.session_id}")
    new, changes = _HANDLERS[event.event_type](state, event)
    stream = f"{event.source.provider}/{event.source.endpoint}"
    seen = new.stream_last_seen
    if stream not in seen or seen[stream] < event.event_time_utc:
        seen = {**seen, stream: event.event_time_utc}
    return (
        new.model_copy(
            update={
                "seq": state.seq + 1,
                "as_of_utc": latest_time(state.as_of_utc, event.event_time_utc),
                "stream_last_seen": seen,
            }
        ),
        changes,
    )


# --------------------------------------------------------------------- helpers


def _observed(kind: type, value: Any, event: EventEnvelope) -> Any:
    # Parametrised with the field's own type so the state serialises exactly.
    return Observed[kind](  # type: ignore[valid-type]
        value=value, source=Provider(event.source.provider), as_of_utc=event.available_at_utc
    )


def _derived(kind: type, value: Any, rule: tuple[str, int], event: EventEnvelope) -> Any:
    return Derived[kind](  # type: ignore[valid-type]
        value=value, rule=rule[0], rule_version=rule[1], as_of_utc=event.available_at_utc
    )


def _from_payload(payload: p.Payload, name: str, event: EventEnvelope, kind: type) -> Any:
    """Observed value of a payload field, its Unknown, or ``None`` if not applicable."""
    value = getattr(payload, name)
    if value is not None:
        return _observed(kind, value, event)
    reason = payload.unknown_reasons.get(name)
    return Unknown(reason=reason) if reason is not None else None


def _value_of(field: Any) -> Any:
    return getattr(field, "value", None)


def _car(state: RaceState, driver_id: str) -> tuple[CarState, Changes]:
    car = state.cars.get(driver_id)
    if car is None:
        return CarState(driver_id=driver_id), (f"cars.{driver_id}",)
    return car, ()


def _with_car(state: RaceState, car: CarState) -> RaceState:
    return state.model_copy(update={"cars": {**state.cars, car.driver_id: car}})


def _update_car(
    state: RaceState, event: EventEnvelope, updates: dict[str, Any]
) -> tuple[RaceState, Changes]:
    """Set fields of the event's car; return the state and the changed paths."""
    driver_id = event.driver_id
    if driver_id is None:  # pragma: no cover - the envelope guarantees it
        raise ValueError(f"{event.event_type} without a driver")
    car, added = _car(state, driver_id)
    changed = {k: v for k, v in updates.items() if getattr(car, k) != v}
    if not changed and not added:
        return state, ()
    car = car.model_copy(update=changed)
    return _with_car(state, car), added + tuple(f"cars.{driver_id}.{k}" for k in changed)


def _tyre_age(car: CarState, event: EventEnvelope) -> Any:
    age_at_start = car.tyre_age_at_stint_start
    if isinstance(age_at_start, Unknown):
        return age_at_start
    if car.stint_start_lap is None:
        return Unknown(reason=UnknownReason.MISSING_IN_SOURCE_RECORD, detail="stint start lap")
    value = derive.tyre_age(age_at_start.value, car.stint_start_lap, car.laps_completed)
    if _value_of(car.tyre_age_laps) == value:
        return car.tyre_age_laps
    return _derived(int, value, derive.TYRE_AGE_RULE, event)


# -------------------------------------------------------------------- handlers


def _lap_completed(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.LapCompleted)
    assert event.driver_id is not None
    assert event.lap is not None
    lap, time = event.lap, event.event_time_utc
    car, added = _car(state, event.driver_id)
    if lap in car.line_times:
        # A second report of a lap already applied (e.g. from another provider):
        # the first one in event order stands.
        return state, (*added, f"cars.{car.driver_id}.line_times.{lap}.repeated")
    newest = lap >= car.laps_completed
    updates: dict[str, Any] = {
        "line_times": {**car.line_times, lap: time},
        "laps_completed": max(car.laps_completed, lap),
    }
    if newest:
        lap_time = _from_payload(payload, "lap_time_ms", event, int)
        updates["last_lap_time_ms"] = lap_time
        # A compound counts as used once a lap of its stint is completed.
        started = car.stint_start_lap
        if started is not None and started <= lap:
            updates["compounds_used"] = _with_compound(car.compounds_used, car.compound)
    position = _from_payload(payload, "position", event, int)
    if position is not None and not isinstance(position, Unknown):
        updates["position"] = position
    car = car.model_copy(update=updates)
    car = car.model_copy(update={"tyre_age_laps": _tyre_age(car, event)})
    changes: list[str] = [*added, f"cars.{car.driver_id}.laps_completed"]

    leader_times = state.leader_line_times
    if lap not in leader_times or time < leader_times[lap]:
        leader_times = {**leader_times, lap: time}
    leader_laps = max(state.leader_laps, car.laps_completed)
    state = state.model_copy(
        update={
            "cars": {**state.cars, car.driver_id: car},
            "leader_line_times": leader_times,
            "leader_laps": leader_laps,
        }
    )
    state, order_changes = _reorder(state, event)
    changes.extend(order_changes)
    if newest:
        state, gap_changes = _gaps_at_line(state, event, lap)
        changes.extend(gap_changes)
    return state, tuple(changes)


def _reorder(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    order = derive.running_order(
        {d: (c.laps_completed, c.line_times.get(c.laps_completed)) for d, c in state.cars.items()}
    )
    cars = dict(state.cars)
    changes = []
    for index, driver_id in enumerate(order, start=1):
        car = cars[driver_id]
        if _value_of(car.order_at_line) != index:
            cars[driver_id] = car.model_copy(
                update={"order_at_line": _derived(int, index, derive.ORDER_RULE, event)}
            )
            changes.append(f"cars.{driver_id}.order_at_line")
    return state.model_copy(update={"cars": cars}), tuple(changes)


def _gaps_at_line(state: RaceState, event: EventEnvelope, lap: int) -> tuple[RaceState, Changes]:
    assert event.driver_id is not None
    car = state.cars[event.driver_id]
    time = car.line_times[lap]
    gap = derive.milliseconds_between(state.leader_line_times[lap], time)
    index = _value_of(car.order_at_line)
    interval: Any = NO_CAR_AHEAD
    if isinstance(index, int) and index > 1:
        ahead = next(c for c in state.cars.values() if _value_of(c.order_at_line) == index - 1)
        ahead_time = ahead.line_times.get(lap)
        interval = (
            _derived(int, derive.milliseconds_between(ahead_time, time), derive.GAP_RULE, event)
            if ahead_time is not None
            else Unknown(
                reason=UnknownReason.MISSING_IN_SOURCE_RECORD,
                detail=f"{ahead.driver_id} has no time for lap {lap}",
            )
        )
    return _update_car(
        state,
        event,
        {
            "gap_to_leader_at_line_ms": _derived(int, gap, derive.GAP_RULE, event),
            "laps_down_at_line": _derived(int, state.leader_laps - lap, derive.GAP_RULE, event),
            "interval_to_ahead_at_line_ms": interval,
        },
    )


def _stint_started(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.StintStarted)
    assert event.driver_id is not None
    car, added = _car(state, event.driver_id)
    compound = _from_payload(payload, "compound", event, NominalCompound)
    # The stint before ran from its first lap to the lap before this one; a set replaced
    # before the start ran no lap. A change of compound needs a stop.
    raced = (
        car.stint_start_lap is not None
        and event.lap is not None
        and (event.lap > car.stint_start_lap)
    )
    used = _with_compound(car.compounds_used, car.compound) if raced else car.compounds_used
    doubtful = car.tyre_history_doubtful or (
        raced
        and car.pit_stops == car.stint_start_pit_stops
        and isinstance(compound, Observed)
        and isinstance(car.compound, Observed)
        and compound.value != car.compound.value
    )
    car = car.model_copy(
        update={
            "compounds_used": used,
            "tyre_history_doubtful": doubtful,
            "stint_start_pit_stops": car.pit_stops,
            "stint_number": _observed(int, payload.stint_number, event),
            "compound": compound,
            "is_new_set": _from_payload(payload, "is_new_set", event, bool),
            "tyre_age_at_stint_start": _from_payload(
                payload, "tyre_age_laps_at_start", event, int
            ),
            "stint_start_lap": event.lap,
        }
    )
    car = car.model_copy(update={"tyre_age_laps": _tyre_age(car, event)})
    prefix = f"cars.{car.driver_id}"
    return _with_car(state, car), (
        *added,
        f"{prefix}.stint_number",
        f"{prefix}.compound",
        f"{prefix}.tyre_age_laps",
    )


def _with_compound(
    used: tuple[NominalCompound, ...], compound: Any
) -> tuple[NominalCompound, ...]:
    """``used`` with an observed ``compound`` added once."""
    if isinstance(compound, Observed) and compound.value not in used:
        return (*used, compound.value)
    return used


def _pit_entry(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    return _update_car(state, event, {"in_pit_lane": _observed(bool, True, event)})


def _pit_exit(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.PitExit)
    assert event.driver_id is not None
    car, _ = _car(state, event.driver_id)
    return _update_car(
        state,
        event,
        {
            "in_pit_lane": _observed(bool, False, event),
            "pit_stops": car.pit_stops + 1,
            "last_pit_lane_ms": _from_payload(payload, "pit_lane_duration_ms", event, int),
        },
    )


def _position_changed(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.PositionChanged)
    return _update_car(state, event, {"position": _observed(int, payload.position, event)})


def _interval_update(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.IntervalUpdate)
    updates = {
        "gap_to_leader_ms": _from_payload(payload, "gap_to_leader_ms", event, int),
        "interval_to_ahead_ms": _from_payload(payload, "interval_to_ahead_ms", event, int),
        "laps_down": _from_payload(payload, "laps_down", event, int),
    }
    return _update_car(state, event, {k: v for k, v in updates.items() if v is not None})


def _race_control(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.RaceControlMessage)
    entry = RaceControlEntry(
        time_utc=event.event_time_utc,
        lap=event.lap,
        category=payload.category,
        flag=payload.flag,
        scope=payload.scope,
        sector=payload.sector,
        message=payload.message,
        driver_ids=payload.driver_ids,
    )
    updates: dict[str, Any] = {"race_control": (*state.race_control, entry)}
    changes = ["race_control"]
    status = derive.track_status_after(
        _value_of(state.track_status),
        category=payload.category,
        flag=payload.flag,
        scope=payload.scope,
        message=payload.message,
        safety_car_start_pending=derive.safety_car_start_pending(
            (e.category, e.message) for e in state.race_control
        ),
    )
    if status is not None and status != _value_of(state.track_status):
        updates["track_status"] = _derived(TrackStatus, status, derive.TRACK_STATUS_RULE, event)
        changes.append("track_status")
    phase = derive.session_phase_after(category=payload.category, message=payload.message)
    if phase is not None and phase != _value_of(state.session_phase):
        updates["session_phase"] = _derived(SessionPhase, phase, derive.SESSION_PHASE_RULE, event)
        changes.append("session_phase")
    return state.model_copy(update=updates), tuple(changes)


def _track_status(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.TrackStatusChanged)
    value = _from_payload(payload, "status", event, TrackStatus)
    return state.model_copy(update={"track_status": value}), ("track_status",)


def _session_status(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.SessionStatusChanged)
    return (
        state.model_copy(update={"session_phase": _observed(SessionPhase, payload.status, event)}),
        ("session_phase",),
    )


def _weather(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.WeatherObserved)
    kinds: dict[str, type] = {
        "air_temp_c": float,
        "track_temp_c": float,
        "humidity_pct": float,
        "pressure_hpa": float,
        "rainfall": bool,
        "wind_speed_mps": float,
        "wind_direction_deg": float,
    }
    updates = {}
    for name, kind in kinds.items():
        value = _from_payload(payload, name, event, kind)
        updates[name] = value if value is not None else NOT_YET
    weather = state.weather.model_copy(update=updates)
    return state.model_copy(update={"weather": weather}), ("weather",)


def _penalty_issued(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.PenaltyIssued)
    assert event.driver_id is not None
    car, _ = _car(state, event.driver_id)
    record = PenaltyRecord(
        penalty_type=payload.penalty_type,
        seconds=payload.seconds,
        issued_utc=event.event_time_utc,
    )
    return _update_car(state, event, {"penalties": (*car.penalties, record)})


def _penalty_served(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.PenaltyServed)
    assert event.driver_id is not None
    car, _ = _car(state, event.driver_id)
    penalties = list(car.penalties)
    for index, record in enumerate(penalties):
        if record.served_utc is None and payload.penalty_type in (None, record.penalty_type):
            penalties[index] = record.model_copy(update={"served_utc": event.event_time_utc})
            return _update_car(state, event, {"penalties": tuple(penalties)})
    driver_id = event.driver_id
    return state, (f"cars.{driver_id}.penalties.unmatched_served",)


def _car_retired(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.CarRetired)
    assert event.driver_id is not None
    car, _ = _car(state, event.driver_id)
    if car.retired_utc is not None:
        return state, ()
    return _update_car(
        state,
        event,
        {"retired_utc": event.event_time_utc, "retirement_reason": payload.reason},
    )


def _data_gap(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    payload = event.payload
    assert isinstance(payload, p.DataGapDetected)
    gap = DataGap(
        stream=payload.stream,
        detector=payload.detector,
        affected_driver_id=payload.affected_driver_id,
        last_seen_utc=payload.last_seen_utc,
        detected_utc=event.event_time_utc,
    )
    return state.model_copy(update={"data_gaps": (*state.data_gaps, gap)}), ("data_gaps",)


def _no_change(state: RaceState, event: EventEnvelope) -> tuple[RaceState, Changes]:
    """Events whose content the race state does not hold (kept in the event log)."""
    if event.driver_id is not None and event.driver_id not in state.cars:
        car, added = _car(state, event.driver_id)
        return _with_car(state, car), added
    return state, ()


_HANDLERS: dict[EventType, Handler] = {
    EventType.SESSION_STATUS_CHANGED: _session_status,
    EventType.TRACK_STATUS_CHANGED: _track_status,
    EventType.RACE_CONTROL_MESSAGE: _race_control,
    EventType.LAP_COMPLETED: _lap_completed,
    EventType.SECTOR_COMPLETED: _no_change,
    EventType.POSITION_CHANGED: _position_changed,
    EventType.INTERVAL_UPDATE: _interval_update,
    EventType.PIT_ENTRY: _pit_entry,
    EventType.PIT_EXIT: _pit_exit,
    EventType.STINT_STARTED: _stint_started,
    EventType.PENALTY_ISSUED: _penalty_issued,
    EventType.PENALTY_SERVED: _penalty_served,
    EventType.CAR_RETIRED: _car_retired,
    EventType.WEATHER_OBSERVED: _weather,
    EventType.OVERTAKE: _no_change,
    EventType.TELEMETRY_BATCH: _no_change,
    EventType.DATA_GAP_DETECTED: _data_gap,
    EventType.HEARTBEAT: _no_change,
}

__all__ = ["Changes", "apply"]
