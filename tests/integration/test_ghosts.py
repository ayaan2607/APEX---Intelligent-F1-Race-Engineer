"""Stored ghosts: never rewritten, revised by adding, served labelled (scratch database)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from apex.api.app import create_app
from apex.core.settings import Settings
from apex.ghost.scenario import Scenario
from apex.storage import schema
from apex.storage.repositories import ghosts
from apex.streaming.ghost_jobs import GhostJobs
from tests.integration.test_pit_windows import engine as engine
from tests.integration.test_team_decisions import season as season

pytestmark = pytest.mark.integration

AT = datetime(2026, 12, 22, 12, tzinfo=UTC)


def result(**more: Any) -> dict[str, Any]:
    return {
        "label": "HYPOTHETICAL",
        "model_versions": {"pace": "1"},
        "engine_version": 2,
        "ghost_version": 1,
        "branch": {"cutoff_utc": "2025-03-16T05:00:00+00:00"},
        **more,
    }


def values(**changes: Any) -> dict[str, Any]:
    return {
        "parent_id": None,
        "session_id": "2025-01-R",
        "driver_id": "d2",
        "branch_lap": 10,
        "world": "hindsight",
        "plan": [[14, "hard"]],
        "iterations": 100,
        "seed": 7,
        "name": "d2 from lap 10: 14:hard",
        "scenario_version": 1,
        "definition_sha256": "0" * 64,
        **changes,
    }


def test_a_ghost_and_its_results_are_never_updated(season: Engine) -> None:
    made = ghosts.add_scenario(season, values(), AT)
    first = ghosts.add_result(season, made, {"lap": 10}, result(x=float("nan")), "test", 1.5, AT)
    later = ghosts.add_result(season, made, {"lap": 10}, result(x=2.0), "test", 1.0, AT)
    assert ghosts.scenario(season, made) is not None
    assert [r["ghost_result_id"] for r in ghosts.results(season, made)] == [first, later]
    assert ghosts.results(season, made)[0]["result"]["x"] is None, "unknown, never NaN"
    latest = ghosts.latest_result(season, made)
    assert latest is not None
    assert latest["ghost_result_id"] == later
    for table, key, row_id in (
        (schema.ghost_scenario, schema.ghost_scenario.c.ghost_scenario_id, made),
        (schema.ghost_result, schema.ghost_result.c.ghost_result_id, first),
    ):
        with pytest.raises(DBAPIError), season.begin() as conn:
            conn.execute(update(table).where(key == row_id).values(created_at=datetime.now(UTC)))


def test_a_revision_is_a_new_ghost_with_its_parent(season: Engine) -> None:
    parent = ghosts.add_scenario(season, values(), AT)
    child = ghosts.add_scenario(season, values(parent_id=parent, plan=[]), AT)
    found = ghosts.scenario(season, child)
    assert found is not None
    assert found["parent_id"] == parent
    assert ghosts.scenario(season, parent)["plan"] == [[14, "hard"]]  # type: ignore[index]
    listed = ghosts.scenarios(season, "2025-01-R")
    assert {g["ghost_scenario_id"] for g in listed} == {parent, child}
    assert ghosts.scenarios(season, "2025-02-R") == []


@pytest.mark.parametrize(
    "changes",
    [{"world": "dreams"}, {"iterations": 0}, {"branch_lap": 0}, {"driver_id": "nobody"}],
)
def test_the_database_refuses_a_ghost_that_cannot_be(
    season: Engine, changes: dict[str, Any]
) -> None:
    with pytest.raises(IntegrityError):
        ghosts.add_scenario(season, values(**changes), AT)


def test_a_result_must_be_hypothetical(season: Engine) -> None:
    made = ghosts.add_scenario(season, values(), AT)
    with pytest.raises(IntegrityError), season.begin() as conn:
        conn.execute(
            schema.ghost_result.insert().values(
                ghost_result_id=made,
                ghost_scenario_id=made,
                label="HISTORICAL",
                snapshot={},
                snapshot_sha256="0" * 64,
                result={},
                model_versions={},
                engine_version=2,
                ghost_version=1,
                code_version="test",
                seconds=1.0,
                created_at=AT,
            )
        )


class _Desk:
    """Stores like the real desk, but simulates nothing."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.__post_init__()

    def __post_init__(self) -> None:
        self.created: list[tuple[Scenario, str | None]] = []

    def create(self, scenario: Scenario, plan_text: str | None = None) -> dict[str, Any]:
        self.created.append((scenario, plan_text))
        made = ghosts.add_scenario(
            self.engine,
            values(
                plan=[list(s) for s in scenario.plan],
                name=scenario.name or "unnamed",
                interventions=scenario.interventions.to_json(),
            ),
            AT,
        )
        return {**ghosts.scenario(self.engine, made), "warnings": ["a warning"]}  # type: ignore[dict-item]

    def compare(self, scenario_ids: Any, robust: bool = True) -> dict[str, Any]:
        if len(scenario_ids) > 4:
            raise ValueError("too many")
        return {
            "label": "HYPOTHETICAL",
            "branch": {"cutoff_utc": "2025-03-16T05:10:00+00:00"},
            "plans": [str(i) for i in scenario_ids],
            "robust": robust,
        }

    def calculate(self, scenario_id: Any) -> dict[str, Any]:
        ghosts.add_result(self.engine, scenario_id, {}, result(), "test", 0.1, AT)
        return {}

    def branch(self, event_id: str, lap: int) -> dict[str, Any]:
        raise LookupError(f"{event_id} has no lap {lap}")


def test_ghost_answers_are_labelled_hypothetical(season: Engine) -> None:
    app = create_app(Settings(), season, ghosts=GhostJobs(Settings(), _Desk(season)))  # type: ignore[arg-type]
    with TestClient(app, headers={"host": "127.0.0.1"}) as http:
        body = {"event_id": "2025-01", "lap": 10, "driver_id": "d2", "plan": "14:hard"}
        made = http.post("/ghosts", json=body)
        assert made.status_code == 201
        answer = made.json()
        assert answer["label"]["hypothetical"] is True
        assert answer["label"]["as_of"].startswith("2025-03-16")
        assert answer["data"]["warnings"] == ["a warning"]
        assert answer["data"]["result"]["label"] == "HYPOTHETICAL"
        assert http.get("/ghosts").json()["label"]["hypothetical"] is True
        bad = http.post("/ghosts", json={**body, "plan": "14:rain"})
        assert bad.status_code == 422
        assert http.get("/races/2025-01/laps/99").status_code == 404
        missing = "00000000-0000-0000-0000-000000000000"
        assert http.get(f"/ghosts/{missing}").status_code == 404


def test_interventions_worlds_and_comparisons_reach_the_desk(season: Engine) -> None:
    desk = _Desk(season)
    app = create_app(Settings(), season, ghosts=GhostJobs(Settings(), desk))  # type: ignore[arg-type]
    with TestClient(app, headers={"host": "127.0.0.1"}) as http:
        body = {
            "event_id": "2025-01",
            "lap": 10,
            "driver_id": "d2",
            "world": "rivals_react",
            "rival": {"rival": "d1", "kind": "undercut", "laps": 2},
            "safety_car": {"first": 12, "last": 20, "compound": "hard", "extra": True},
            "team": {"plan": "real", "order_lap": 30},
            "calculate": False,
        }
        made = http.post("/ghosts", json=body)
        assert made.status_code == 201, made.text
        scenario, plan_text = desk.created[-1]
        assert plan_text == "real"
        assert scenario.world == "rivals_react"
        parts = scenario.interventions
        assert parts.rival is not None
        assert parts.rival.laps == 2
        assert parts.neutral is not None
        assert parts.neutral.extra
        assert parts.team is not None
        assert parts.team.plan is None
        assert parts.team.order_lap == 30
        stored = made.json()["data"]["interventions"]
        assert stored["rival"]["rival"] == "d1"
        for wrong in (
            {"rival": {"rival": "d1", "laps": 11}},
            {"safety_car": {"first": 12, "last": 20, "compound": "wet"}},
            {"safety_car": {"first": 20, "last": 12, "compound": "hard"}},
            {"world": "somewhere"},
        ):
            assert http.post("/ghosts", json={**body, **wrong}).status_code == 422
        ids = [made.json()["data"]["ghost_scenario_id"]] * 2
        compared = http.post("/ghosts/compare", json={"scenario_ids": ids, "robustness": False})
        assert compared.status_code == 200
        assert compared.json()["label"]["hypothetical"] is True
        assert compared.json()["data"]["robust"] is False
        too_many = http.post("/ghosts/compare", json={"scenario_ids": ids * 3})
        assert too_many.status_code == 422
