"""On which lap a pit stop really was, when the source contradicts itself.

OpenF1 gives each stop a lap number and the time the car left the pits. At the 2026
Australian GP ten of 26 stops carry the number of a much later lap (a stop in minute 16
"on lap 46"). The time is right: it falls just after the start of the car's out-lap. A
number one lap off the time is normal and left alone (the timing line may lie before or
after the garages).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

TOLERANCE = 1


def pit_lap(
    given: int | None,
    exit_time: datetime,
    laps: Mapping[int, tuple[datetime | None, bool | None]],
) -> int | None:
    """The lap a stop belongs to.

    Args:
        given: The source's lap number.
        exit_time: When the car left the pits.
        laps: Per lap of the car: its start and whether it is an out-lap.

    Returns:
        ``given``, or the lap before the one under way at ``exit_time`` if the two differ
        by more than :data:`TOLERANCE` and the lap under way is certain: an out-lap, or
        the next lap's start is on record. While laps are still missing nothing changes.
    """
    started = {lap: start for lap, (start, _) in laps.items() if start is not None}
    under_way = [lap for lap, start in started.items() if start <= exit_time]
    if given is None or not under_way:
        return given
    lap = max(under_way)
    certain = laps[lap][1] is True or lap + 1 in started
    if not certain or lap < 2 or abs(given - (lap - 1)) <= TOLERANCE:
        return given
    return lap - 1


__all__ = ["pit_lap"]
