"""Values in words; what is not known stays visible as that."""

from __future__ import annotations

from apex.dashboard import wording as w

NAMES = w.Names(
    [
        {"driver_id": "norris", "code": "NOR", "name": "Lando Norris", "team": "McLaren"},
        {"driver_id": "nobody", "code": None, "name": "No Body", "team": "None"},
    ]
)


def test_names() -> None:
    assert (NAMES.short("norris"), NAMES.short("nobody")) == ("NOR", "nobody")
    assert NAMES.full("max_verstappen") == "Max Verstappen"
    assert NAMES.text("norris: pit now") == "Lando Norris: pit now"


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
