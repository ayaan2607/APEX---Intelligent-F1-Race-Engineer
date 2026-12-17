"""On which lap a car's tyre stints really begin.

For some races OpenF1 dates a stint from the in-lap instead of the out-lap, so the new tyre
seems to be on the car one lap before the stop. It does so stint by stint: in one race, and
even for one car, some stints are right and others early. The car's out-laps show which.

This is the only place that decides it. Stored history, live mode and every other reader of
stints use it, so they cannot disagree. The source values are never changed.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class StintLap(StrEnum):
    """Where a stint's first lap comes from."""

    GIVEN = "given"
    """As the source has it, and nothing speaks against it."""
    CORRECTED = "corrected"
    """One lap later than the source has it: that lap is the out-lap."""
    DOUBTFUL = "doubtful"
    """As the source has it, but the car has no out-lap there, nor provably one lap later."""


@dataclass(frozen=True, slots=True)
class StintSpan:
    """Laps of one stint.

    Attributes:
        first: First lap.
        last: Last lap; ``first - 1`` for a stint without a completed lap.
        status: Where ``first`` comes from.
    """

    first: int | None
    last: int | None
    status: StintLap


type _Cost = tuple[int, int, int]


def stint_spans(
    stints: Mapping[int, tuple[int | None, int | None]],
    laps: Mapping[int, bool | None],
    pit_laps: Collection[int],
) -> dict[int, StintSpan]:
    """Match a car's stints to its out-laps, in order.

    Every stint from the second on begins on the lap given or on the next one. Chosen is the
    combination that leaves the fewest stints without an out-lap, then the fewest on the same
    lap, then the fewest changes. A stint is only moved onto a proven out-lap, and only when the
    lap it is moved from is on record: otherwise that lap may itself be an out-lap we missed.

    Args:
        stints: Stint number -> first and last lap as the source has them.
        laps: Lap number -> out-lap flag, for every lap on record.
        pit_laps: Laps on which a stop is recorded (in-laps).

    Returns:
        Stint number -> its laps, in order.
    """
    # A flag on lap 1 is a start from the pit lane.
    out_laps = {lap for lap, flag in laps.items() if flag and lap > 1}
    out_laps |= {lap + 1 for lap in pit_laps}
    numbers = sorted(stints)
    later = [(n, lap) for n in numbers if n > 1 and (lap := stints[n][0]) is not None]
    firsts = dict(later) if (found := _match(later, out_laps, laps)) is None else found
    spans: dict[int, StintSpan] = {}
    for number, following in zip(numbers, [*numbers, None][1:], strict=True):
        given, last = stints[number]
        first = firsts.get(number, given)
        if following is not None and last is not None:
            next_given = stints[following][0]
            if next_given == last + 1 and firsts[following] != next_given:
                last += 1  # it ran until the next stint began
        if first != given:
            status = StintLap.CORRECTED
        elif number in firsts and first not in out_laps:
            status = StintLap.DOUBTFUL
        else:
            status = StintLap.GIVEN
        spans[number] = StintSpan(first, last, status)
    return spans


def spans_of_cars(
    stints: Iterable[Mapping[str, Any]],
    laps: Iterable[Mapping[str, Any]],
    pits: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str, int], StintSpan]:
    """:func:`stint_spans` for rows of the ``timing`` tables of races and sprints.

    Not for other sessions: out-laps there begin runs, and a run is not a stop.

    Returns:
        (session, driver, stint number) -> its laps.
    """
    given: dict[tuple[str, str], dict[int, tuple[int | None, int | None]]] = defaultdict(dict)
    flags: dict[tuple[str, str], dict[int, bool | None]] = defaultdict(dict)
    stops: dict[tuple[str, str], set[int]] = defaultdict(set)
    for row in stints:
        car = (row["session_id"], row["driver_id"])
        given[car][row["stint_number"]] = (row["lap_start"], row["lap_end"])
    for row in laps:
        flags[(row["session_id"], row["driver_id"])][row["lap_number"]] = row["is_pit_out_lap"]
    for row in pits:
        if row["lap_number"] is not None:
            stops[(row["session_id"], row["driver_id"])].add(row["lap_number"])
    return {
        (*car, number): span
        for car, mine in given.items()
        for number, span in stint_spans(mine, flags[car], stops[car]).items()
    }


def _match(
    later: list[tuple[int, int]], out_laps: Collection[int], laps: Mapping[int, bool | None]
) -> dict[int, int] | None:
    """First lap of each stint, or ``None`` if the stints are not in order of laps."""
    best: dict[int, tuple[_Cost, dict[int, int]]] = {0: ((0, 0, 0), {})}
    for number, given in later:
        options = [given]
        if given + 1 in out_laps and laps.get(given) is not None:
            options.append(given + 1)
        step: dict[int, tuple[_Cost, dict[int, int]]] = {}
        for previous, ((unmatched, shared, moved), firsts) in best.items():
            for lap in options:
                if lap < previous:
                    continue
                cost = (
                    unmatched + (lap not in out_laps),
                    shared + (lap == previous),
                    moved + (lap != given),
                )
                if lap not in step or cost < step[lap][0]:
                    step[lap] = (cost, {**firsts, number: lap})
        if not step:
            return None
        best = step
    return min(best.values(), key=lambda entry: entry[0])[1]


__all__ = ["StintLap", "StintSpan", "spans_of_cars", "stint_spans"]
