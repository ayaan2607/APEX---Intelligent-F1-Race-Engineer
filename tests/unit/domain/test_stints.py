"""Where a car's stints really begin (cases from stored races, see each test)."""

from __future__ import annotations

from collections.abc import Collection

import pytest

from apex.domain.stints import StintLap, spans_of_cars, stint_spans

Given = list[tuple[int, int]]


def laps(last: int, out_laps: Collection[int]) -> dict[int, bool | None]:
    return {lap: lap in out_laps for lap in range(1, last + 1)}


def solved(
    given: Given, last: int, out_laps: Collection[int], pits: Collection[int] = ()
) -> list[tuple[int | None, int | None]]:
    spans = stint_spans(dict(enumerate(given, 1)), laps(last, out_laps), pits)
    return [(s.first, s.last) for s in spans.values()]


def statuses(given: Given, last: int, out_laps: Collection[int]) -> list[StintLap]:
    return [
        s.status for s in stint_spans(dict(enumerate(given, 1)), laps(last, out_laps), ()).values()
    ]


def test_a_stint_on_its_out_lap_stays() -> None:
    given = [(1, 15), (16, 40), (41, 58)]
    assert solved(given, 58, {16, 41}) == given
    assert set(statuses(given, 58, {16, 41})) == {StintLap.GIVEN}


def test_a_stint_on_the_in_lap_begins_on_the_out_lap() -> None:
    """Leclerc, Melbourne 2024."""
    given = [(1, 8), (9, 33), (34, 58)]
    assert solved(given, 58, {10, 35}) == [(1, 9), (10, 34), (35, 58)]
    assert statuses(given, 58, {10, 35}) == [
        StintLap.GIVEN,
        StintLap.CORRECTED,
        StintLap.CORRECTED,
    ]


def test_a_recorded_stop_proves_the_out_lap_without_a_flag() -> None:
    assert solved([(1, 8), (9, 20)], 20, (), pits={9}) == [(1, 9), (10, 20)]


def test_stints_on_consecutive_laps_move_together() -> None:
    """Alonso, Melbourne 2025: through the pit lane three times behind the safety car."""
    given = [(1, 1), (2, 2), (3, 3), (4, 32)]
    assert solved(given, 33, {3, 4, 5}) == [(1, 2), (3, 3), (4, 4), (5, 32)]


def test_right_and_early_stints_of_one_car_are_told_apart() -> None:
    """Verstappen, Melbourne 2023."""
    given = [(1, 7), (8, 55), (56, 57), (58, 58)]
    assert solved(given, 59, {9, 56, 58}) == [(1, 8), (9, 55), (56, 57), (58, 58)]


def test_a_stint_without_a_lap_keeps_its_place_among_early_ones() -> None:
    """Bottas, Melbourne 2023: out-laps 54, 55 and 56, and tyre ages 0, 1 and 2."""
    given = [(1, 0), (1, 7), (8, 52), (53, 54), (55, 54), (55, 56), (57, 58)]
    assert solved(given, 58, {2, 9, 54, 55, 56, 58}) == [
        (1, 1),
        (2, 8),
        (9, 53),
        (54, 54),
        (55, 55),
        (56, 57),
        (58, 58),
    ]


def test_tyres_changed_after_a_red_flag_on_lap_one() -> None:
    """Monaco 2024: both stints are dated lap 1."""
    assert solved([(1, 0), (1, 78)], 78, {2}) == [(1, 1), (2, 78)]


def test_a_pit_lane_start_is_not_a_stop() -> None:
    given = [(1, 24), (25, 43)]
    assert solved(given, 52, {1, 26}) == [(1, 25), (26, 43)]


def test_a_second_visit_to_the_pits_does_not_move_a_right_stint() -> None:
    """A drive-through on the lap after the stop."""
    given = [(1, 9), (10, 30)]
    assert solved(given, 30, {10, 11}) == given


@pytest.mark.parametrize(
    ("given", "out_laps"),
    [
        ([(1, 32), (33, 57)], {27}),  # Albon, Miami 2025
        ([(1, 2), (3, 70)], {35}),  # Tsunoda, Spielberg 2023
        ([(1, 1), (2, 12)], set()),  # changed on the grid
    ],
)
def test_a_start_that_nothing_supports_stays_and_is_doubtful(
    given: Given, out_laps: set[int]
) -> None:
    assert solved(given, 70, out_laps) == given
    assert statuses(given, 70, out_laps)[1] is StintLap.DOUBTFUL


def test_without_the_record_of_the_in_lap_nothing_is_moved() -> None:
    """The stint may be right and its own out-lap lost."""
    seen = {lap: lap == 10 for lap in range(1, 21) if lap != 9}
    spans = stint_spans({1: (1, 8), 2: (9, 20)}, seen, ())
    assert (spans[2].first, spans[2].status) == (9, StintLap.DOUBTFUL)
    unknown: dict[int, bool | None] = {**seen, 9: None}
    assert stint_spans({1: (1, 8), 2: (9, 20)}, unknown, ())[2].first == 9


def test_unknown_laps_and_unordered_stints_are_left_alone() -> None:
    spans = stint_spans({1: (1, 5), 2: (None, None), 3: (9, None)}, laps(20, {10}), ())
    assert [(s.first, s.last) for s in spans.values()] == [(1, 5), (None, None), (10, None)]
    given = [(1, 1), (10, 10), (2, 17), (18, 30)]
    assert solved(given, 30, {3, 11, 19}) == given


def test_a_car_without_stints_has_no_spans() -> None:
    assert stint_spans({}, laps(5, ()), ()) == {}


def test_a_later_stint_is_corrected_before_the_first_one_has_arrived() -> None:
    assert stint_spans({2: (9, 20)}, laps(20, {10}), ())[2].first == 10


def test_cars_and_sessions_are_kept_apart() -> None:
    stints: list[dict[str, object]] = [
        {"session_id": s, "driver_id": d, "stint_number": n, "lap_start": a, "lap_end": b}
        for s, d in (("r1", "ada"), ("r1", "bo"), ("r2", "ada"))
        for n, a, b in ((1, 1, 8), (2, 9, 20))
    ]
    flags: list[dict[str, object]] = [
        {"session_id": s, "driver_id": d, "lap_number": lap, "is_pit_out_lap": lap == out}
        for s, d, out in (("r1", "ada", 10), ("r1", "bo", 9), ("r2", "ada", None))
        for lap in range(1, 21)
    ]
    pits: list[dict[str, object]] = [
        {"session_id": "r2", "driver_id": "ada", "lap_number": 9},
        {"session_id": "r1", "driver_id": "bo", "lap_number": None},
    ]
    spans = spans_of_cars(stints, flags, pits)
    assert {k[:2]: s.first for k, s in spans.items() if k[2] == 2} == {
        ("r1", "ada"): 10,
        ("r1", "bo"): 9,
        ("r2", "ada"): 10,
    }
