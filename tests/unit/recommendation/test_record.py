"""The recommendation record: complete, explained and reproducible."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

import numpy as np
import pytest

from apex.domain.enums import EventMode
from apex.recommendation import explain
from apex.recommendation.record import REQUIRED, Recommendation
from apex.simulation.engine import SC
from apex.strategy.optimiser import Optimiser
from apex.strategy.team import TeamOptimiser
from tests.unit.racestate.factory import T0
from tests.unit.strategy.test_optimiser import CONFIG as SINGLE
from tests.unit.strategy.test_optimiser import setup, snapshot
from tests.unit.strategy.test_team import CONFIG
from tests.unit.strategy.test_team import setup as team_setup


def record(**changes: Any) -> Recommendation:
    decision = Optimiser(setup(), "d2", SINGLE).decide(False)
    decision = replace(decision, driver_id="d", position=4)
    race = replace(snapshot(), lap=decision.lap)
    values: dict[str, Any] = {
        "session_id": "2024-01-R",
        "mode": EventMode.REPLAY,
        "subject": "car",
        "team_id": None,
        "drivers": ("d",),
        "lap": decision.lap,
        "moment_utc": T0,
        "triggers": ("lap completed",),
        "status": "issued",
        "withheld_reason": None,
        "state_hash": "abc",
        "inputs_sha256": "def",
        "race_state": explain.race_state(race, ["d"]),
        "action": decision.action,
        "alternatives": explain.car_alternatives(decision),
        "benefit": explain.car_benefit(decision),
        "risk": explain.car_risk(decision),
        "uncertainty": explain.car_uncertainty(decision),
        "competitors": (),
        "assumptions": {"dry_only": True},
        "reasons": explain.car_reasons(decision, race, []),
        "change_conditions": explain.car_conditions(decision),
        "versions": {"optimiser": 1},
        "unknown": {"competitors": "nobody near"},
    }
    return Recommendation(**{**values, **changes})


def test_every_required_part_has_a_value_or_a_reason() -> None:
    found = record()
    for name in REQUIRED:
        assert getattr(found, name) or found.unknown[name]
    for name in REQUIRED:
        empty: Any = {} if name in ("race_state", "assumptions", "versions") else ()
        with pytest.raises(ValueError, match=name):
            record(
                **{name: None if name == "action" else empty, "unknown": {"competitors": "x"}}
                if name != "competitors"
                else {"unknown": {}}
            )


def test_a_withheld_record_needs_its_reason() -> None:
    with pytest.raises(ValueError, match="needs a reason"):
        record(status="withheld")
    with pytest.raises(ValueError, match="must not have one"):
        record(withheld_reason="red flag")


def test_the_hash_covers_the_advice_and_not_the_run() -> None:
    one, two = record(), record()
    assert one.content_sha256() == two.content_sha256()
    assert record(action="pit now for soft").content_sha256() != one.content_sha256()
    assert record(race_state={"x": np.float64(1.5)}).content()["race_state"] == {"x": 1.5}
    run = uuid4()
    assert one.recommendation_id(run) == two.recommendation_id(run)
    assert one.recommendation_id(run) != one.recommendation_id(uuid4())


def test_the_numbers_are_those_of_the_decision() -> None:
    decision = Optimiser(setup(neutral=SC), "d2", SINGLE).decide(False)
    found = explain.car_alternatives(decision)
    assert [a.rank for a in found] == list(range(1, len(decision.options) + 1))
    assert found[0].action == decision.action
    assert [a.points for a in found] == [o.points for o in decision.options]
    benefit, other = explain.car_benefit(decision), explain.rival_action(decision)
    assert benefit is not None
    assert other is not None
    assert benefit["points"] == pytest.approx(decision.chosen.points - other.points)
    assert benefit["against"] != decision.action
    assert benefit["clear"] is not other.tie
    flips = [c.name for c in decision.sensitivity if c.flips]
    text = " ".join(explain.car_conditions(decision))
    assert all(name in text for name in flips)
    assert "recalculated after a safety car" in text


def test_team_parts_come_from_the_joint_decision() -> None:
    decision = TeamOptimiser(team_setup(neutral=SC), ("d2", "d3"), CONFIG).decide((False, False))
    found = explain.team_alternatives(decision)
    assert found[0].plan == decision.chosen.pair
    assert found[0].difference == 0.0
    assert all(a.difference <= 0 or not a.detail["allowed"] for a in found)
    assert "d2: " in explain.team_action(decision)
    assert explain.team_benefit(decision)["clear"] == decision.coordinated
    assert set(explain.team_risk(decision)["given_up_for_the_team"]) == {"d2", "d3"}
    race = snapshot()
    cars = tuple(replace(c, driver_id=f"d{k}", in_pit=k == 2) for k, c in enumerate(race.cars))
    reasons = " ".join(explain.team_reasons(decision, replace(race, cars=cars)))
    assert "d2 is in the pit lane" in reasons
    assert "d3 is in the pit lane" not in reasons
    assert explain.car_state(replace(race, cars=cars), "d2")["in_pit_lane"]


def test_a_cheap_stop_the_plan_counts_on_is_named() -> None:
    decision = Optimiser(setup(), "d2", SINGLE).decide(False)
    assert decision.chosen.cheap_stop is None
    assert not any("one stop more" in c for c in explain.car_conditions(decision))
    counted = replace(decision, chosen=replace(decision.chosen, cheap_stop="medium"))
    assert any(c.endswith("one stop more, for medium") for c in explain.car_conditions(counted))
