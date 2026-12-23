"""Ghost runs: the same seed gives the same answer, and nothing is shared or changed."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from typing import Any

import pytest

from apex.ghost import run as ghost_run
from apex.ghost.run import LABEL, simulate_ghost
from apex.ghost.scenario import HINDSIGHT, Scenario
from apex.ghost.world import World
from apex.simulation.snapshot import CarState, RaceSnapshot
from tests.unit.strategy.test_pit_window import setup

ITERATIONS = 200


def world(baseline: tuple[tuple[int, str], ...] = ((18, "hard"),)) -> World:
    """Six cars on mediums at the end of lap 10 of 30; d2 really stops on lap 18."""
    race_setup = setup(lap=10)
    cars = tuple(
        CarState(
            c.driver_id, k + 1, 3.0 * k, False, 0, "medium", 11.0, 0, None, False, ("medium",)
        )
        for k, c in enumerate(race_setup.cars)
    )
    snapshot = RaceSnapshot("2025-01-R", "test", 10, race_setup.laps, "green", 35.0, cars)
    race = SimpleNamespace(
        event_id="2025-01",
        total_laps=race_setup.laps,
        context=SimpleNamespace(versions={}),
        finish_range=None,
    )
    return World(race, HINDSIGHT, "d2", snapshot, race_setup, baseline, 0, (), ())  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def no_stored_race(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reality needs a stored race; these tests have none."""
    empty: dict[str, Any] = {
        "label": "HISTORICAL",
        "laps": [],
        "position": [],
        "plan": "18:hard",
        "finish_position": None,
        "retired": None,
    }
    monkeypatch.setattr(ghost_run, "reality", lambda _: empty)


def scenario(plan: tuple[tuple[int, str], ...], seed: int = 7) -> Scenario:
    return Scenario("2025-01", 10, "d2", plan, iterations=ITERATIONS, seed=seed)


def result(plan: tuple[tuple[int, str], ...], seed: int = 7) -> dict[str, Any]:
    return simulate_ghost(world(), scenario(plan, seed)).result


def test_the_same_scenario_gives_the_same_result() -> None:
    first, again = result(((14, "hard"),)), result(((14, "hard"),))
    assert json.dumps(first, sort_keys=True) == json.dumps(again, sort_keys=True)
    other_seed = result(((14, "hard"),), seed=8)
    assert other_seed["timelines"]["ghost"] != first["timelines"]["ghost"]


def test_the_real_plan_has_no_effect() -> None:
    same = result(((18, "hard"),))
    assert same["same_plan"]
    effect = same["effect"]
    assert effect["places_gained"]["mean"] == 0
    assert effect["points_gained"]["mean"] == 0
    assert effect["p_same"] == 1
    assert same["timelines"]["ghost"] == same["timelines"]["baseline"]


def test_a_result_is_labelled_and_can_be_stored() -> None:
    found = result(((14, "hard"),))
    assert found["label"] == LABEL == "HYPOTHETICAL"
    assert found["branch"]["lap"] == 10
    json.dumps(found, allow_nan=False)  # unknown values are None, never NaN
    line = found["timelines"]["ghost"]["timeline"]
    assert line["laps"][0] == 10
    assert line["laps"][-1] == 30
    assert line["stops_mean"][0] == 0
    assert line["stops_mean"][-1] == pytest.approx(1)
    assert found["timelines"]["ghost"]["timeline"]["stop_share"][4] == 1, "stops after lap 14"


def test_an_earlier_stop_changes_the_ghost_only() -> None:
    found = result(((12, "hard"),))
    ghost, base = found["timelines"]["ghost"], found["timelines"]["baseline"]
    assert ghost["timeline"]["stop_share"][2] == 1
    assert base["timeline"]["stop_share"][2] == 0
    assert base["timeline"]["stop_share"][8] == 1, "the baseline keeps the real stop on lap 18"
    places = found["effect"]["places_gained"]
    assert places["low"] <= places["mean"] <= places["high"]


def test_simulating_changes_nothing_shared() -> None:
    shared = world()
    before = copy.deepcopy(shared.setup)
    first = simulate_ghost(shared, scenario(((14, "hard"),))).result
    simulate_ghost(shared, scenario(((22, "soft"),)))
    assert shared.setup == before
    assert simulate_ghost(shared, scenario(((14, "hard"),))).result == first


def test_more_real_stops_than_the_simulator_follows_are_refused() -> None:
    busy = world(((12, "hard"), (16, "soft"), (20, "hard"), (24, "soft")))
    with pytest.raises(ValueError, match="no baseline"):
        simulate_ghost(busy, scenario(((14, "hard"),)))
