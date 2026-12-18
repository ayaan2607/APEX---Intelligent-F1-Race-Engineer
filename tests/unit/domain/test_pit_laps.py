"""The lap of a pit stop whose number and time contradict each other."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from apex.domain.pit_laps import pit_lap

T0 = datetime(2026, 3, 8, 4, 3, tzinfo=UTC)
Laps = dict[int, tuple[datetime | None, bool | None]]


def laps(last: int, out: int | None = None) -> Laps:
    return {n: (T0 + timedelta(seconds=90 * (n - 1)), n == out) for n in range(1, last + 1)}


def after(lap: int, seconds: float = 10) -> datetime:
    """Shortly after the start of ``lap``."""
    return T0 + timedelta(seconds=90 * (lap - 1) + seconds)


def test_a_number_far_from_the_time_is_replaced() -> None:
    assert pit_lap(46, after(12), laps(58, out=12)) == 11


def test_a_number_one_lap_off_is_normal() -> None:
    for given in (10, 11, 12):
        assert pit_lap(given, after(12), laps(58, out=12)) == given


def test_nothing_changes_while_the_later_laps_are_missing() -> None:
    """Live, laps may arrive after the stop: lap 9 is then not proof of anything."""
    assert pit_lap(11, after(12), laps(9)) == 11
    assert pit_lap(11, after(12), {}) == 11


def test_an_unknown_number_stays_unknown() -> None:
    assert pit_lap(None, after(12), laps(58, out=12)) is None
