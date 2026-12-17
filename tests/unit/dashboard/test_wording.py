"""Values in words; what is not known stays visible as that."""

from __future__ import annotations

from typing import Any

from apex.dashboard import wording as w

NAMES = w.Names(
    [
        {"driver_id": "norris", "code": "NOR", "name": "Lando Norris", "team": "McLaren"},
        {"driver_id": "nobody", "code": None, "name": "No Body", "team": "None"},
    ]
)


def car(**changes: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "driver_id": "norris",
        "position": 2,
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


def test_names() -> None:
    assert (NAMES.short("norris"), NAMES.short("nobody")) == ("NOR", "nobody")
    assert NAMES.full("max_verstappen") == "Max Verstappen"
    assert NAMES.text("norris: pit now") == "Lando Norris: pit now"


def test_the_running_order() -> None:
    (row,) = w.order_rows([car()], ["norris"], NAMES)
    assert row == {
        "": "▶",
        "Pos": "2",
        "Driver": "NOR",
        "Team": "McLaren",
        "Gap": "+12.3",
        "Ahead": w.NOT_KNOWN,
        "Tyre": w.NOT_KNOWN,
        "Age": "0",
        "Stops": "1",
        "Last lap": "1:32.456",
        "Notes": "",
    }
    (out,) = w.order_rows([car(retired=True)], [], NAMES)
    assert (out["Pos"], out["Gap"], out["Notes"]) == (w.NOT_KNOWN, w.NOT_KNOWN, "out")
    (lapped,) = w.order_rows([car(laps_down=2)], [], NAMES)
    assert lapped["Gap"] == "+2 laps"


def test_penalties_are_named() -> None:
    found = [
        {"type": "time_penalty", "seconds": 5, "served": True},
        {"type": "drive_through", "seconds": None, "served": False},
    ]
    assert w.notes_on_car(car(penalties=found)) == "penalty 5 s served, penalty drive through"


def test_numbers_of_a_team_are_per_car() -> None:
    risk = {"separate_plan_risk": {"norris": {"stop_loss_s": 21.4, "p_lose_places": 0.1}}}
    assert w.numbers(risk, NAMES) == [
        ("Time lost by stopping, NOR", "21.4 s"),
        ("Chance to finish further back than now, NOR", "10%"),
    ]
    assert w.numbers({"per_car": {"norris": 0.5}}, NAMES) == [("Points gained, NOR", "0.50")]
    found = dict(w.numbers({"finish_80": [2.0, 7.0], "clear": True, "places": None}, NAMES))
    assert list(found.values()) == ["P2 to P7", "yes", w.NOT_KNOWN]


def test_plans_and_ages() -> None:
    assert w.plan([[25, "hard"], [41, "soft"]]) == "lap 25 hard, lap 41 soft"
    assert w.plan([]) == "no further stop"
    assert w.age(59) == "59 seconds"
    assert w.age(3600) == "1 hour"
    assert w.age(86_400 * 800) == "2 years"
    assert w.assumptions({"dry_only": True, "notes": []}) == [
        {"Assumption": "Dry races only", "Value": "yes"}
    ]
