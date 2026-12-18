"""Named, versioned rules that derive race-state values from observed ones.

Each rule's name and version is recorded in the :class:`~apex.domain.values.Derived`
value it produces. Change a rule's logic, bump its version.

Track status and session phase from race control
    OpenF1 has no track-status feed (decision E3), so both live and replay derive
    them here from race-control messages. Rules, checked against every 2024 race:

    * ``VIRTUAL SAFETY CAR DEPLOYED`` -> VSC; ``VIRTUAL SAFETY CAR ENDING`` ->
      VSC ending. Since 2026 also ``VSC DEPLOYED`` and ``VSC ENDING`` (version 3).
    * Category ``SafetyCar`` and ``SAFETY CAR DEPLOYED`` -> safety car (also from
      VSC, as at the 2024 Chinese GP).
    * Flag ``RED`` with scope ``Track`` -> red. In races since 2026 only the text
      ``RED FLAG - RACE SUSPENDED`` (version 3).
    * ``TRACK CLEAR`` (flag ``CLEAR``, scope ``Track``) -> green, except during a red
      flag: the 2024 Japanese GP shows TRACK CLEAR while the race was still
      suspended.
    * ``SESSION STARTED`` -> green (start, and restart after a red flag), or safety
      car when that start was announced behind the safety car since the previous
      ``SESSION STARTED`` (``... BEHIND THE SAFETY CAR``, ``RACE WILL RESUME ... -
      ROLLING START PROCEDURE``; version 2, 2025 Belgian GP, 2023 Dutch GP; ``SAFETY CAR
      LIGHTS ON``; version 3, 2026 Monaco GP). OpenF1
      sends no ``SAFETY CAR DEPLOYED`` for these. The announcement itself changes
      nothing, so a red flag stays red until the session restarts.
    * ``ROLLING START`` or ``STANDING START`` -> green (the field is released; a
      formation lap behind the safety car can still end in a standing start, as at
      the 2025 Miami sprint and British GP). Either also cancels a pending start
      behind the safety car.

    ``SAFETY CAR IN THIS LAP``, ``SAFETY CAR WILL ENTER PITS ...`` and ``GREEN LIGHT -
    PIT EXIT OPEN`` change nothing: the safety car ends at the next ``TRACK CLEAR`` or
    ``ROLLING START``. When neither follows a rolling restart, the rest of the race
    stays under the safety car: laps are lost to analysis, never mislabelled green.
    Sector yellow flags are not a track status; they stay in the race-control log.

Running order and gaps at the timing line
    Cars are ordered by laps completed (more first), then by when they completed
    their last lap (earlier first). A car's gap is the time between its crossing
    of lap L and the first crossing of lap L by any car; its interval is the time
    behind the car directly ahead's crossing of the same lap. These are the values
    a lap chart shows; between crossings they are not updated.

Tyre age
    Laps already on the set at the start of the stint plus the laps completed since
    the stint began.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime

from apex.domain import safety_car_messages as wording
from apex.domain.enums import SessionPhase, TrackStatus

TRACK_STATUS_RULE = ("track_status_from_race_control", 3)
SESSION_PHASE_RULE = ("session_phase_from_race_control", 1)
ORDER_RULE = ("order_at_line", 1)
GAP_RULE = ("gap_at_line", 1)
TYRE_AGE_RULE = ("tyre_age_from_stint", 1)

# Messages marking the moment the field is released at a start or restart.
_RELEASES = frozenset({"ROLLING START", "STANDING START"})

_SESSION_PHASES = {
    "SESSION STARTED": SessionPhase.STARTED,
    "SESSION ABORTED": SessionPhase.ABORTED,
    "SESSION FINISHED": SessionPhase.FINISHED,
}


def track_status_after(
    current: TrackStatus | None,
    *,
    category: str,
    flag: str | None,
    scope: str | None,
    message: str,
    safety_car_start_pending: bool = False,
) -> TrackStatus | None:
    """Return the track status a race-control message sets, or ``None`` if none.

    Args:
        current: Track status before the message, if known.
        category: Message category (``Flag``, ``SafetyCar``, ...).
        flag: Flag, if any.
        scope: Scope (``Track``, ``Sector``, ``Driver``), if any.
        message: Message text.
        safety_car_start_pending: A start behind the safety car was announced since
            the last ``SESSION STARTED`` (:func:`safety_car_start_pending`).

    Returns:
        The new track status, or ``None`` when the message does not change it.
    """
    text = message.strip().upper()
    if re.match(wording.VSC_DEPLOYED, text):
        return TrackStatus.VSC
    if re.match(wording.VSC_ENDING, text):
        return TrackStatus.VSC_ENDING
    if category == wording.CATEGORY and re.match(wording.SC_DEPLOYED, text):
        return TrackStatus.SAFETY_CAR
    if (flag == "RED" and scope == "Track") or re.match(wording.RED_FLAG, text):
        return TrackStatus.RED
    if flag == "CLEAR" and scope == "Track" and current is not TrackStatus.RED:
        return TrackStatus.GREEN
    if text in _RELEASES:
        return TrackStatus.GREEN
    if category == "SessionStatus" and text.startswith("SESSION STARTED"):
        return TrackStatus.SAFETY_CAR if safety_car_start_pending else TrackStatus.GREEN
    return None


def announces_safety_car_start(message: str) -> bool:
    """Whether a message announces a start or restart behind the safety car."""
    text = message.strip().upper()
    return (
        "BEHIND THE SAFETY CAR" in text
        or (text.startswith("RACE WILL RESUME") and "ROLLING START" in text)
        or re.match(wording.LIGHTS_ON, text) is not None
    )


def safety_car_start_pending(messages: Iterable[tuple[str, str]], pending: bool = False) -> bool:
    """Whether the next session start will be behind the safety car.

    Args:
        messages: ``(category, message)`` of the race-control messages so far, in
            order.
        pending: Whether a start was already pending before ``messages``.

    Returns:
        True if a start behind the safety car was announced after the last
        ``SESSION STARTED``, ``ROLLING START`` or ``STANDING START``.
    """
    for category, message in messages:
        text = message.strip().upper()
        if announces_safety_car_start(text):
            pending = True
        elif text in _RELEASES or (
            category == "SessionStatus" and text.startswith("SESSION STARTED")
        ):
            pending = False
    return pending


def session_phase_after(*, category: str, message: str) -> SessionPhase | None:
    """Return the session phase a race-control message announces, or ``None``.

    Args:
        category: Message category; only ``SessionStatus`` messages count.
        message: Message text (``SESSION STARTED``, ``SESSION ABORTED``,
            ``SESSION FINISHED``).

    Returns:
        The phase, or ``None`` for any other message.
    """
    if category != "SessionStatus":
        return None
    return _SESSION_PHASES.get(message.strip().upper())


def running_order(
    laps_and_times: dict[str, tuple[int, datetime | None]],
) -> list[str]:
    """Order cars at the timing line.

    Args:
        laps_and_times: Per driver, laps completed and the time the last one was
            completed. Cars with no completed lap are left out.

    Returns:
        Driver IDs, leader first. Ties (same lap, same time) are broken by driver ID
        so the order is deterministic.
    """
    running = [
        (-laps, time, driver_id)
        for driver_id, (laps, time) in laps_and_times.items()
        if laps > 0 and time is not None
    ]
    return [driver_id for _, _, driver_id in sorted(running)]


def milliseconds_between(earlier: datetime, later: datetime) -> int:
    """Return ``later - earlier`` in whole milliseconds, rounded half to even."""
    return round((later - earlier).total_seconds() * 1000)


def tyre_age(age_at_start: int, stint_start_lap: int, laps_completed: int) -> int:
    """Return laps on the current set.

    Args:
        age_at_start: Laps already on the set when the stint began.
        stint_start_lap: First lap of the stint.
        laps_completed: Laps the car has completed in the session.

    Returns:
        ``age_at_start`` plus the stint's completed laps (never negative).
    """
    return age_at_start + max(0, laps_completed - (stint_start_lap - 1))


__all__ = [
    "GAP_RULE",
    "ORDER_RULE",
    "SESSION_PHASE_RULE",
    "TRACK_STATUS_RULE",
    "TYRE_AGE_RULE",
    "announces_safety_car_start",
    "milliseconds_between",
    "running_order",
    "safety_car_start_pending",
    "session_phase_after",
    "track_status_after",
    "tyre_age",
]
