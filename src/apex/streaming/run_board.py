"""The picture of a running race that people see (decision U2).

:func:`build_board` turns the race state, the advice in force and the open alerts into plain
values. It calculates nothing new. A value that is not known is ``None`` and its reason is
listed under ``unknown``; nothing is filled in.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from apex.domain.values import Derived, Observed, Unknown
from apex.features.feed import RaceFeed
from apex.racestate.state import CarState, RaceState
from apex.streaming.advised_replay import AdviceListener

BOARD_VERSION = 1
MESSAGES = 12
"""Race-control messages shown."""
_CAR_FIELDS = {
    "position": ("order_at_line", "position"),
    "gap_to_leader_ms": ("gap_to_leader_at_line_ms", "gap_to_leader_ms"),
    "interval_ahead_ms": ("interval_to_ahead_at_line_ms", "interval_to_ahead_ms"),
    "laps_down": ("laps_down_at_line", "laps_down"),
    "last_lap_ms": ("last_lap_time_ms",),
    "compound": ("compound",),
    "tyre_age_laps": ("tyre_age_laps",),
    "in_pit_lane": ("in_pit_lane",),
}
_WEATHER = ("air_temp_c", "track_temp_c", "rainfall", "humidity_pct", "wind_speed_mps")


def _first(holder: Any, names: tuple[str, ...]) -> tuple[Any, str | None]:
    """The first known of several fields, else why the first is unknown."""
    reason = None
    for name in names:
        found = getattr(holder, name)
        if isinstance(found, Observed | Derived):
            return getattr(found.value, "value", found.value), None
        if reason is None and isinstance(found, Unknown):
            reason = found.reason.value
    return None, reason


def car_row(car: CarState, team_id: str | None) -> dict[str, Any]:
    """One line of the running order."""
    out: dict[str, Any] = {
        "driver_id": car.driver_id,
        "team_id": team_id,
        "laps": car.laps_completed,
        "stops": car.pit_stops,
        "retired": car.retired_utc is not None,
        "penalties": [
            {
                "type": p.penalty_type.value,
                "seconds": p.seconds,
                "served": p.served_utc is not None,
            }
            for p in car.penalties
        ],
    }
    unknown = {}
    for name, fields in _CAR_FIELDS.items():
        out[name], reason = _first(car, fields)
        if reason is not None:
            unknown[name] = reason
    return {**out, "unknown": unknown}


def running_order(state: RaceState, teams: Mapping[str, str]) -> list[dict[str, Any]]:
    """Every car: running ones by position, then those without one, then retired ones."""
    rows = [car_row(car, teams.get(d)) for d, car in state.cars.items()]
    rows.sort(
        key=lambda r: (
            r["retired"],
            r["position"] is None,
            r["position"] or 0,
            -r["laps"],
            r["driver_id"],
        )
    )
    return rows


def build_board(
    feed: RaceFeed,
    listener: AdviceListener | None,
    run_id: uuid.UUID,
    *,
    now: datetime | None,
    playback: Mapping[str, Any],
    problems: list[dict[str, Any]],
) -> dict[str, Any]:
    """The race at this moment.

    Args:
        feed: The race.
        listener: Who gives the advice, if anybody.
        run_id: The run, which identifies the advice.
        now: Race time.
        playback: Status, speed and what can be controlled.
        problems: What is wrong with the data now.
    """
    state = feed.state
    return {
        "version": BOARD_VERSION,
        "session_id": state.session_id,
        "race_time_utc": None if now is None else now.isoformat(),
        "lap": state.leader_laps,
        "total_laps": None if listener is None else listener.adviser.total_laps,
        "track_status": feed.track_status(),
        "session_phase": _first(state, ("session_phase",))[0],
        "weather": {name: _first(state.weather, (name,))[0] for name in _WEATHER},
        "cars": running_order(state, feed.context.teams),
        "race_control": [
            {
                "time_utc": m.time_utc.isoformat(),
                "lap": m.lap,
                "flag": m.flag,
                "message": m.message,
            }
            for m in reversed(state.race_control[-MESSAGES:])
        ],
        "playback": dict(playback),
        "data_problems": problems,
        "advice": [] if listener is None else listener.overview(run_id),
        "calculating": listener is not None and listener.calculating,
    }


__all__ = ["BOARD_VERSION", "build_board", "car_row", "running_order"]
