"""Ghost scenarios: parsing, what defines one, and which plans are refused or warned about."""

from __future__ import annotations

from dataclasses import replace

import pytest

from apex.ghost.scenario import (
    AS_KNOWN_THEN,
    MAX_ITERATIONS,
    Scenario,
    check_plan,
    parse_plan,
    plan_text,
)
from apex.simulation.snapshot import CarState, RaceSnapshot


def car(
    name: str = "a",
    place: int = 1,
    compound: str = "medium",
    age: float = 11.0,
    used: tuple[str, ...] = ("medium",),
    in_pit: bool = False,
) -> CarState:
    return CarState(name, place, 2.0 * place, False, 0, compound, age, 0, None, in_pit, used)


def snapshot(*cars: CarState, notes: tuple[str, ...] = ()) -> RaceSnapshot:
    return RaceSnapshot("2025-01-R", "test", 10, 57, "green", 35.0, cars or (car(),), notes)


def test_a_plan_is_read_and_written_the_same_way() -> None:
    assert parse_plan("25:hard, 41:Soft") == ((25, "hard"), (41, "soft"))
    assert parse_plan("none") == parse_plan("") == ()
    assert plan_text(((25, "hard"), (41, "soft"))) == "25:hard,41:soft"
    assert plan_text(()) == "none"
    for bad in ("25", "hard:25", "25:hard:x"):
        with pytest.raises(ValueError, match=r"\w"):
            parse_plan(bad)


def test_a_scenario_is_defined_by_what_changes_its_result() -> None:
    one = Scenario("2025-01", 10, "a", ((20, "hard"),))
    named = replace(one, name="my idea", parent_id="b6f0c9d6-0000-0000-0000-000000000000")
    assert one.session_id == "2025-01-R"
    assert one.sha256() == named.sha256(), "a name or a parent changes no number"
    for changed in (
        replace(one, plan=((21, "hard"),)),
        replace(one, world=AS_KNOWN_THEN),
        replace(one, seed=8),
        replace(one, iterations=2000),
        replace(one, lap=11),
    ):
        assert changed.sha256() != one.sha256()


@pytest.mark.parametrize(
    "changes",
    [
        {"world": "dreams"},
        {"iterations": 0},
        {"iterations": MAX_ITERATIONS + 1},
        {"lap": 0},
        {"event_id": "2025-1"},
    ],
)
def test_a_scenario_that_cannot_be_run_is_refused(changes: dict[str, object]) -> None:
    given: dict[str, object] = {"event_id": "2025-01", "lap": 10, "driver_id": "a", "plan": ()}
    with pytest.raises(ValueError, match=r"\w"):
        Scenario(**{**given, **changes})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("plan", "reason"),
    [
        (((10, "hard"),), "laps 11 to 56"),
        (((57, "hard"),), "laps 11 to 56"),
        (((20, "intermediate"),), "not a dry compound"),
        (((30, "hard"), (20, "soft")), "in order"),
        (((20, "hard"), (20, "soft")), "in order"),
        (((15, "hard"), (25, "soft"), (35, "hard"), (45, "soft")), "at most 3"),
    ],
)
def test_plans_that_cannot_be_driven_are_refused(
    plan: tuple[tuple[int, str], ...], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        check_plan(plan, snapshot(), "a")


def test_a_car_in_the_pit_lane_or_not_running_is_refused() -> None:
    with pytest.raises(ValueError, match="pit lane"):
        check_plan(((20, "hard"),), snapshot(car(in_pit=True)), "a")
    with pytest.raises(LookupError):
        check_plan(((20, "hard"),), snapshot(), "nobody")


def test_a_drivable_plan_is_kept_with_its_warnings() -> None:
    fine = check_plan(((30, "hard"),), snapshot(), "a")
    assert fine.plan == ((30, "hard"),)
    assert fine.warnings == ()
    assert any("tyre sets" in a for a in fine.assumptions)
    one_compound = check_plan(((30, "medium"),), snapshot(), "a")
    assert any("two-compound rule" in w for w in one_compound.warnings)
    staying_out = check_plan((), snapshot(), "a")
    assert any("two-compound rule" in w for w in staying_out.warnings)
    assert any("medium tyres 57 laps old" in w for w in staying_out.warnings)


def test_tyre_age_counts_laps_run_before_the_branch() -> None:
    # Softs 12 laps old at the start of lap 11 (11 laps done): stopping after lap 19 makes 20.
    used = car(compound="soft", age=12.0, used=("soft",))
    assert check_plan(((19, "hard"),), snapshot(used), "a").warnings == ()
    long = check_plan(((20, "hard"),), snapshot(used), "a").warnings
    assert long == (
        "soft tyres 21 laps old by the end of their stint: more than the 20 laps the tyre"
        " model is trusted for, so their pace is uncertain",
    )


def test_doubtful_history_of_the_car_is_passed_on() -> None:
    notes = ("a: tyre history doubtful", "b: something else")
    checked = check_plan(((30, "hard"),), snapshot(notes=notes), "a")
    assert checked.warnings == ("a: tyre history doubtful",)
