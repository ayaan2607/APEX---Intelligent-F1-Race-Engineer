"""Named, versioned rules that derive race-state values from observed ones.

Each rule's name and version is recorded in the :class:`~apex.domain.values.Derived`
value it produces. Change a rule's logic, bump its version.

Track status and session phase from race control
    OpenF1 has no track-status feed (decision E3), so both live and replay derive
    them here from race-control messages. Rules, checked against every 2024 race:

    * ``VIRTUAL SAFETY CAR DEPLOYED`` -> VSC; ``VIRTUAL SAFETY CAR ENDING`` ->
      VSC ending.
    * Category ``SafetyCar`` and ``SAFETY CAR DEPLOYED`` -> safety car (also from
      VSC, as at the 2024 Chinese GP).
    * Flag ``RED`` with scope ``Track`` -> red.
    * ``TRACK CLEAR`` (flag ``CLEAR``, scope ``Track``) -> green, except during a red
      flag: the 2024 Japanese GP shows TRACK CLEAR while the race was still
      suspended.
    * ``SESSION STARTED`` -> green (start, and restart after a red flag).

    ``SAFETY CAR IN THIS LAP`` and ``GREEN LIGHT - PIT EXIT OPEN`` change nothing.
    Sector yellow flags are not a track status; they stay in the race-control log.
    Not covered: a restart behind the safety car after a red flag is shown as green.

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

from datetime import datetime

from apex.domain.enums import SessionPhase, TrackStatus

TRACK_STATUS_RULE = ("track_status_from_race_control", 1)
SESSION_PHASE_RULE = ("session_phase_from_race_control", 1)
ORDER_RULE = ("order_at_line", 1)
GAP_RULE = ("gap_at_line", 1)
TYRE_AGE_RULE = ("tyre_age_from_stint", 1)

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
) -> TrackStatus | None:
    """Return the track status a race-control message sets, or ``None`` if none.

    Args:
        current: Track status before the message, if known.
        category: Message category (``Flag``, ``SafetyCar``, ...).
        flag: Flag, if any.
        scope: Scope (``Track``, ``Sector``, ``Driver``), if any.
        message: Message text.

    Returns:
        The new track status, or ``None`` when the message does not change it.
    """
    text = message.strip().upper()
    if text.startswith("VIRTUAL SAFETY CAR DEPLOYED"):
        return TrackStatus.VSC
    if text.startswith("VIRTUAL SAFETY CAR ENDING"):
        return TrackStatus.VSC_ENDING
    if category == "SafetyCar" and text.startswith("SAFETY CAR DEPLOYED"):
        return TrackStatus.SAFETY_CAR
    if flag == "RED" and scope == "Track":
        return TrackStatus.RED
    if flag == "CLEAR" and scope == "Track" and current is not TrackStatus.RED:
        return TrackStatus.GREEN
    if category == "SessionStatus" and text.startswith("SESSION STARTED"):
        return TrackStatus.GREEN
    return None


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
    "milliseconds_between",
    "running_order",
    "session_phase_after",
    "track_status_after",
    "tyre_age",
]
