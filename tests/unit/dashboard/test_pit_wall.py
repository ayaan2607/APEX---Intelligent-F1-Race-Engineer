"""What the race screen makes of a picture: unknown stays unknown, laps are as on television."""

from __future__ import annotations

from typing import Any

import pytest

from apex.dashboard import pit_wall as p


def car(driver: str, position: int | None = None, **changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "driver_id": driver,
        "position": position,
        "laps": 26,
        "laps_down": 0,
        "gap_to_leader_ms": 12_340,
        "interval_ahead_ms": None,
        "compound": None,
        "tyre_age_laps": 0,
        "stops": 1,
        "last_lap_ms": 92_456,
        "retired": False,
        "in_pit_lane": None,
        "penalties": [],
    }
    return {**row, **changes}


def board(**changes: Any) -> dict[str, Any]:
    cars = [car("a", 1), car("b", 2), car("c", 3), car("d", retired=True)]
    row = {"lap": 26, "total_laps": 52, "playback": {"last_lap": 52}, "cars": cars}
    return {**row, "race_time_utc": None, **changes}


def option(rank: int, *stops: tuple[int, str], tie: bool = False, **detail: Any) -> dict[str, Any]:
    now = bool(stops) and stops[0][0] == 27
    return {
        "rank": rank,
        "action": "pit now for hard" if now else "stay out",
        "plan": [[list(s) for s in stops]],
        "position": 2.4,
        "detail": {"tie": tie, **detail},
    }


@pytest.mark.parametrize(("done", "driven"), [(0, 1), (26, 27), (51, 52), (52, 52)])
def test_the_lap_is_the_one_being_driven(done: int, driven: int) -> None:
    assert p.driven_lap(board(lap=done)) == driven


def test_without_a_known_distance_nothing_is_cut_off() -> None:
    assert p.driven_lap(board(lap=60, total_laps=None, playback={})) == 61


@pytest.mark.parametrize(
    ("action", "plan", "said"),
    [
        ("pit now for hard", [(27, "hard")], ("Box now", "for hard tyres")),
        (
            "stay out, pit on lap 31 for hard",
            [(31, "hard")],
            ("Stay out", "box at the end of lap 31 for hard (in 4 laps)"),
        ),
        (
            "stay out, pit on lap 28 for soft",
            [(28, "soft")],
            ("Stay out", "box at the end of lap 28 for soft (in 1 lap)"),
        ),
        ("stay out to the flag", [], ("Stay out", "to the flag, no further stop")),
        ("something new", [], ("something new", "")),
    ],
)
def test_a_call_in_the_words_of_a_pit_wall(
    action: str, plan: list[tuple[int, str]], said: tuple[str, str]
) -> None:
    assert p.call(action, plan, 27) == said


def test_the_window_shows_only_laps_that_were_compared() -> None:
    options = [
        option(1, (31, "hard")),
        option(2, (29, "hard"), tie=True),
        option(3, (27, "hard"), position_after_stop=5.4),
        option(4),
        option(5, (31, "soft")),
    ]
    assert p.pit_laps(options) == {27: "worse", 29: "tie", 31: "best"}
    assert p.box_now(options) == ("hard", "about P5")
    assert p.box_now(options[:2]) is None


def test_the_cars_next_to_ours() -> None:
    shown = board()
    assert [c and c["driver_id"] for c in p.neighbours(shown, "b")] == ["a", "c"]
    assert [c and c["driver_id"] for c in p.neighbours(shown, "a")] == [None, "b"]
    assert [c and c["driver_id"] for c in p.neighbours(shown, "c")] == ["b", None]
    assert p.neighbours(shown, "d") == (None, None)


def test_tyres_are_told_apart_without_colour_and_unknown_ones_are_not_guessed() -> None:
    assert ">S<" in p.tyre("soft")
    assert 'aria-label="hard"' in p.tyre("hard")
    assert "not known" in p.tyre(None)
    assert "<script>" not in p.tyre("<script>")


def test_what_is_not_known_about_a_rival_is_said() -> None:
    profile: dict[str, Any] = {
        "inferences": {"pace_vs_focus_s": -0.21},
        "predictions": {
            "next_stop_lap": 30,
            "next_stop_range": [27, 38],
            "we_undercut": 0.62,
            "it_undercuts": None,
        },
    }
    ahead = dict(p.rival_rows(profile, ahead=True))
    assert ahead["Pace"] == "0.21 s a lap faster"
    assert ahead["Will probably stop"] == "lap 30 (27 to 38)"
    assert ahead["You undercut it"] == "62% chance"
    assert dict(p.rival_rows(profile, ahead=False))["It undercuts you"] == "not known"


def test_what_rules_out_every_call_is_said_plainly() -> None:
    assert "only learned dry racing" in str(p.no_call("cars on wet-weather tyres: dry races only"))
    assert "race is stopped" in str(p.no_call("red flag: free tyre change not modelled"))
    assert p.no_call("norris is in the pit lane") is None
    assert "Earlier calls" in str(p.no_call("expired: the session is over"))
    assert p.no_call(None) is None


def test_a_what_if_ends_in_one_plain_sentence() -> None:
    effect: dict[str, Any] = {
        "places_gained": {"mean": -1.32},
        "p_ghost_ahead": 0.03,
        "p_same": 0.34,
        "p_ghost_behind": 0.63,
    }
    assert p.verdict(effect).startswith("About 1.3 places lost on average.")
    assert "behind in 63%" in p.verdict(effect)
    effect["places_gained"]["mean"] = None
    assert "not known" in p.verdict(effect)
