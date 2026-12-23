"""Ghost interventions and comparisons (Milestone 31) on a synthetic race."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from apex.ghost import interventions as ghost_interventions
from apex.ghost.compare import compare
from apex.ghost.run import simulate_ghost
from apex.ghost.scenario import (
    AS_KNOWN_THEN,
    HINDSIGHT,
    WORLD_SETTINGS,
    Interventions,
    NeutralStop,
    RivalMove,
    Scenario,
    TeamMove,
    interventions_from,
    parse_window,
    world_of,
)
from apex.ghost.world import World
from tests.unit.ghost.test_run import ITERATIONS, no_stored_race, world

__all__ = ["no_stored_race"]  # the fixture is used here too

REAL_STOPS = {"d0": ((16, "hard"),), "d1": ((20, "hard"),), "d2": ((18, "hard"),)}
TEAMS = {"d0": "t0", "d1": "t1", "d2": "t2", "d3": "t2", "d4": "t4", "d5": "t5"}


class _Response:
    def predict(self, rows: Any) -> np.ndarray:
        return np.full(rows.height, 0.4)


def race_world(kind: str = HINDSIGHT) -> World:
    base = world()
    race = SimpleNamespace(
        event_id="2025-01",
        total_laps=base.race.total_laps,
        context=SimpleNamespace(versions={}, window=SimpleNamespace(response=_Response())),
        double_stop_s=6.0,
        finish_range=None,
        teams=lambda: TEAMS,
        teammate=lambda d: next((m for m, t in TEAMS.items() if t == TEAMS[d] and m != d), None),
    )
    reaction = 0 if WORLD_SETTINGS[kind][1] == "real" else 10
    return replace(base, race=race, kind=kind, reaction_laps=reaction)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def real_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real stops of the synthetic race (there is no stored race)."""
    monkeypatch.setattr(
        ghost_interventions, "real_plan", lambda _race, _snap, d: REAL_STOPS.get(d, ())
    )


def scenario(plan: tuple[tuple[int, str], ...] = (), **parts: Any) -> Scenario:
    return Scenario(
        "2025-01", 10, "d2", plan, iterations=ITERATIONS, interventions=Interventions(**parts)
    )


def test_an_undercut_is_placed_before_the_rivals_stop_and_weighs_its_reply() -> None:
    move = RivalMove("d1", "undercut", laps=2)
    found = simulate_ghost(race_world(), scenario(rival=move)).result
    rival = found["interventions"]["rival"]
    assert found["timelines"]["ghost"]["plan"] == "18:hard"
    assert rival["rival_stop"] == {"lap": 20, "compound": "hard", "source": "real", "share": 1.0}
    assert rival["ghost_stop_lap"] == 18
    assert rival["p_cover"] == 0.4
    keep, cover = rival["keeps_plan"]["p_ahead"], rival["covers"]["p_ahead"]
    assert rival["p_ahead"] == pytest.approx(0.4 * cover + 0.6 * keep, abs=1e-4)
    assert rival["covers"]["plan"] == "19:hard"
    assert any("rival-response model" in a for a in found["assumptions"])


def test_one_lap_before_and_an_overcut_weigh_no_reply() -> None:
    one = simulate_ghost(race_world(), scenario(rival=RivalMove("d1", "undercut"))).result
    part = one["interventions"]["rival"]
    assert part["covers"] is None
    assert part["p_cover"] is None
    assert any("no reply to weigh" in n for n in part["notes"])
    over = simulate_ghost(race_world(), scenario(rival=RivalMove("d1", "overcut", laps=2))).result
    assert over["interventions"]["rival"]["ghost_stop_lap"] == 22
    assert over["interventions"]["rival"]["covers"] is None


def test_a_rival_move_that_is_already_past_or_without_a_stop_is_refused() -> None:
    with pytest.raises(ValueError, match="already past"):
        simulate_ghost(race_world(), scenario(rival=RivalMove("d0", "undercut", laps=6)))
    with pytest.raises(ValueError, match="no further stop"):
        simulate_ghost(race_world(), scenario(rival=RivalMove("d4", "undercut")))
    with pytest.raises(ValueError, match="give no plan"):
        scenario(((14, "hard"),), rival=RivalMove("d1"))


def test_where_rivals_follow_the_policy_the_rivals_stop_is_predicted() -> None:
    """The most common stop lap in Baseline: the synthetic rivals all stop on lap 18."""
    found = simulate_ghost(
        race_world(AS_KNOWN_THEN), scenario(rival=RivalMove("d1", "undercut", laps=2))
    ).result
    rival = found["interventions"]["rival"]
    assert rival["rival_stop"] == {
        "lap": 18,
        "compound": "hard",
        "source": "predicted",
        "share": 1.0,
    }
    assert rival["ghost_stop_lap"] == 16


def test_a_safety_car_stop_reports_how_often_it_fired_and_warns() -> None:
    rule = NeutralStop(11, 17, "hard")
    found = simulate_ghost(race_world(AS_KNOWN_THEN), scenario(((18, "hard"),), neutral=rule))
    part = found.result["interventions"]["neutral"]
    assert 0.0 <= part["p_fired"] <= 1.0
    assert sum(part["laps"].values()) == pytest.approx(part["p_fired"], abs=1e-3)
    assert all(11 <= int(lap) <= 17 for lap in part["laps"])
    assert any("safety car" in w for w in found.result["warnings"])
    with pytest.raises(ValueError, match="must start after lap 10"):
        simulate_ghost(race_world(), scenario(((18, "hard"),), neutral=NeutralStop(9, 15, "hard")))


def test_a_team_part_changes_the_teammate_and_states_the_team_order() -> None:
    team = TeamMove(((14, "hard"),), order_lap=20)
    run = simulate_ghost(race_world(), scenario(((18, "hard"),), team=team))
    part = run.result["interventions"]["team"]
    assert part["teammate"] == "d3"
    assert part["plan"] == "14:hard"
    gained = part["team_points_ghost"] - part["team_points_baseline"]
    assert part["team_points_gained"]["mean"] == pytest.approx(gained, abs=1e-2)
    assert any("assumed 0.5 s" in a for a in run.result["assumptions"])
    assert run.team_points is not None
    alone = TeamMove(order_lap=20)
    lonely = replace(race_world(), race=replace_teams(race_world(), {"d2": "t2"}))
    with pytest.raises(ValueError, match="no teammate"):
        simulate_ghost(lonely, scenario(((18, "hard"),), team=alone))


def replace_teams(w: World, teams: dict[str, str]) -> Any:
    race = SimpleNamespace(**vars(w.race))
    race.teams = lambda: teams
    race.teammate = lambda d: None
    return race


def test_no_intervention_leaves_a_format_1_result_alone() -> None:
    plain = simulate_ghost(race_world(), scenario(((14, "hard"),))).result
    assert "interventions" not in plain
    old = Scenario("2025-01", 10, "d2", ((14, "hard"),))
    assert "interventions" not in old.definition()


def test_a_comparison_gives_each_ghosts_own_numbers_on_the_same_draws() -> None:
    w = race_world(AS_KNOWN_THEN)
    plans = [
        scenario(((18, "hard"),)),
        scenario(((14, "hard"),)),
        scenario(((18, "hard"),), neutral=NeutralStop(11, 17, "hard")),
    ]
    found = compare(w, plans)
    for plan, alone in zip(found["plans"], plans, strict=True):
        own = simulate_ghost(w, alone).result
        assert plan["effect"] == own["effect"]
        assert plan["plan"] == own["timelines"]["ghost"]["plan"]
    assert sum(found["p_best"]) == pytest.approx(1.0, abs=1e-3)
    assert sorted(p["rank"] for p in found["plans"]) == [1, 2, 3]
    assert found["label"] == "HYPOTHETICAL"
    cases = found["robustness"]["cases"]
    assert {c["case"] for c in cases} >= {"pit loss 10 % lower", "no further safety car"}
    again = compare(w, plans)
    assert json.dumps(found, sort_keys=True) == json.dumps(again, sort_keys=True)


def test_only_ghosts_of_one_moment_are_compared() -> None:
    w = race_world()
    other = replace(scenario(((14, "hard"),)), iterations=ITERATIONS + 1)
    with pytest.raises(ValueError, match="iterations differs"):
        compare(w, [scenario(((18, "hard"),)), other])
    with pytest.raises(ValueError, match="compare 2 to 4"):
        compare(w, [scenario(((18, "hard"),))])


def test_interventions_are_read_from_plain_values_and_stored_as_json() -> None:
    parts = interventions_from(
        rival="d1",
        kind="overcut",
        laps=2,
        sc_window="20-30",
        sc_compound="hard",
        sc_extra=True,
        mate_plan="real",
        order_lap=40,
    )
    assert parts.rival == RivalMove("d1", "overcut", None, 2)
    assert parts.neutral == NeutralStop(20, 30, "hard", True)
    assert parts.team == TeamMove(None, 40, False)
    assert Interventions.from_json(json.loads(json.dumps(parts.to_json()))) == parts
    assert interventions_from(mate_plan="25:hard").team == TeamMove(((25, "hard"),))
    assert interventions_from().empty()
    assert parse_window("25") == (25, 25)
    with pytest.raises(ValueError, match="not a lap window"):
        interventions_from(sc_window="x-y", sc_compound="hard")
    with pytest.raises(ValueError, match="needs the tyre"):
        interventions_from(sc_window="20-30")
    with pytest.raises(ValueError, match="1 to 10"):
        RivalMove("d1", laps=11)
    with pytest.raises(ValueError, match="window"):
        NeutralStop(30, 20, "hard")


def test_worlds_are_two_settings() -> None:
    assert world_of("real", "real") == HINDSIGHT
    assert world_of("policy", "drawn") == AS_KNOWN_THEN
    assert world_of("policy", "real") == "rivals_react"
    assert world_of("real", "drawn") == "drawn_neutralisations"
    with pytest.raises(ValueError, match="no world"):
        world_of("policy", "maybe")


def test_a_stored_row_reads_back_with_its_interventions_and_a_name() -> None:
    from apex.ghost.desk import default_name, scenario_of

    parts = Interventions(
        RivalMove("d1", "undercut", None, 2),
        NeutralStop(20, 30, "hard", True),
        TeamMove(((25, "hard"),), 40),
    )
    made = Scenario("2025-01", 10, "d2", (), interventions=parts)
    row = {
        "session_id": "2025-01-R",
        "branch_lap": 10,
        "driver_id": "d2",
        "plan": [],
        "world": HINDSIGHT,
        "iterations": 1000,
        "seed": 7,
        "name": "",
        "parent_id": None,
        "scenario_version": 2,
        "interventions": json.loads(json.dumps(parts.to_json())),
    }
    assert scenario_of(row) == made
    assert scenario_of({**row, "interventions": {}}).interventions.empty()
    name = default_name(made)
    assert name.startswith("d2 from lap 10: undercut d1 (2 laps before)")
    assert "extra stop for hard if neutralised on laps 20-30" in name
    assert "teammate 25:hard" in name
    assert "team order from lap 40" in name
    assert (
        default_name(Scenario("2025-01", 10, "d2", ((14, "hard"),))) == "d2 from lap 10: 14:hard"
    )


def test_ahead_once_stopped_waits_for_both_stops_in_each_simulated_race() -> None:
    from apex.ghost.interventions import ahead_once_stopped
    from apex.simulation.engine import SimulationResult

    laps = 8
    times = np.zeros((2, 2, laps + 1))
    times[:, 0, :] = np.arange(laps + 1) * 90.0
    times[:, 1, :] = np.arange(laps + 1) * 90.0 - 5.0  # the rival leads by 5 s...
    times[0, 1, 4:] += 20.0  # ...until its stop on lap 3 in race 0 (seen at the end of lap 4)
    stops = np.zeros((2, 2, laps + 1), dtype=np.int16)
    stops[:, 0, 2:] = 1  # the car stops on lap 2 in both races
    stops[0, 1, 3:] = 1  # the rival stops on lap 3 in race 0 and never in race 1
    result = SimulationResult(
        drivers=("me", "them"),
        position=np.array([[1, 2], [2, 1]]),
        finish_time_s=times[:, :, -1],
        laps_completed=np.full((2, 2), laps),
        stops=stops[:, :, -1].astype(np.int64),
        sc_count=np.zeros(2, dtype=np.int64),
        vsc_count=np.zeros(2, dtype=np.int64),
        seed=1,
        deterministic=False,
        race_time_by_lap=times,
        stops_by_lap=stops,
    )
    found = ahead_once_stopped(result, 0, 1, 1)
    assert found["p_ahead"] == 0.5  # ahead after both stops in race 0; behind at the flag in 1
    assert found["rival_stopped"] == 0.5
    assert found["races"] == 2
