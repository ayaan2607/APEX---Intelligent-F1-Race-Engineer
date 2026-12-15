"""Championship standings and stored team decisions (scratch database)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from apex.domain.enums import EventFormat, Provider
from apex.simulation.snapshot import RaceSnapshot
from apex.storage import schema
from apex.strategy.standings import Standings, standings_before
from apex.strategy.team import TeamOptimiser
from apex.strategy.team_runs import LapTeamDecision, store_team_decisions
from tests.integration.test_pit_windows import T0, _Clock
from tests.integration.test_pit_windows import engine as engine
from tests.unit.strategy.test_team import CONFIG, setup

pytestmark = pytest.mark.integration


@pytest.fixture
def season(engine: Engine) -> Engine:
    """Round 1 (race), round 2 (sprint and race), teams x (d0, d1) and y (d2, d3)."""
    with engine.begin() as conn:
        run: UUID = conn.execute(select(schema.ingestion_run.c.run_id)).scalar_one()
        prov = {"source_provider": Provider.MANUAL.value, "ingestion_run_id": run}
        for team in ("x", "y"):
            conn.execute(
                insert(schema.team).values(team_id=team, name=team, lineage_id=team, **prov)
            )
        conn.execute(
            insert(schema.event).values(
                event_id="2025-02",
                year=2025,
                round=2,
                name="Second Grand Prix",
                circuit_id="test",
                format=EventFormat.CONVENTIONAL.value,
                **prov,
            )
        )
        sessions = (
            ("2025-01", "R", 0, (25.0, 0.0, 18.0, 15.0)),
            ("2025-02", "S", 7, (0.0, 8.0, 7.0, None)),
            ("2025-02", "R", 8, (1.0, 25.0, 0.0, 0.0)),
        )
        for event_id, kind, day, points in sessions:
            session_id = f"{event_id}-{kind}"
            conn.execute(
                insert(schema.session).values(
                    session_id=session_id,
                    event_id=event_id,
                    session_type=kind,
                    lifecycle="completed",
                    start_utc=T0 + timedelta(days=day),
                    start_utc_source=Provider.MANUAL.value,
                    **prov,
                )
            )
            for k, value in enumerate(points):
                who = {"session_id": session_id, "driver_id": f"d{k}", "car_number": k + 1}
                team = "x" if k < 2 else "y"
                conn.execute(insert(schema.session_entry).values(team_id=team, **who, **prov))
                conn.execute(insert(schema.session_result).values(points=value, **who, **prov))
    return engine


def test_standings_stop_before_the_race(season: Engine) -> None:
    before = standings_before(season, "2025-02")
    assert before.races == 1
    assert {d: s.points for d, s in before.drivers.items()} == {
        "d0": 25.0,
        "d2": 25.0,
        "d3": 15.0,
        "d1": 8.0,
    }
    assert (before.drivers["d0"].place, before.drivers["d2"].place) == (1, 1)
    assert {t: s.points for t, s in before.teams.items()} == {"y": 40.0, "x": 33.0}
    view = before.to_dict(("d0", "d1"), "x")
    assert view["team"] == {"points": 33.0, "place": 2, "ahead": 7.0, "behind": None}
    assert view["drivers"]["d1"] == {"points": 8.0, "place": 4, "ahead": 7.0, "behind": None}
    # Nothing has been scored before the first race.
    assert standings_before(season, "2025-01").drivers == {}
    with pytest.raises(LookupError, match="no start time"):
        standings_before(season, "2025-03")


def test_team_decisions_are_stored(season: Engine) -> None:
    decision = TeamOptimiser(setup(), ("d2", "d3"), CONFIG).decide((False, False))
    snapshot = RaceSnapshot("2025-01-R", "test", 10, 30, "green", 35.0, (), cutoff_utc=T0)
    found = [LapTeamDecision(10, decision, snapshot), LapTeamDecision(11, skipped="red flag")]
    stored = store_team_decisions(
        season,
        "2025-01",
        "y",
        found,
        {"stop_policy": "v1"},
        (2023, 2024),
        7.0,
        Standings({}, {}, 0),
        CONFIG,
        "test",
        _Clock(),
    )
    assert stored == 1
    with season.connect() as conn:
        row = conn.execute(select(schema.team_evaluation)).one()
    assert (row.team_id, row.driver_1_id, row.driver_2_id) == ("y", "d2", "d3")
    assert row.coordinated == decision.coordinated
    assert (row.action_1, row.action_2) == tuple(c.action for c in decision.chosen.cars)
    assert len(row.options) == len(decision.options)
    assert row.assumptions["double_stop_s"] == 7.0
    assert row.assumptions["position_swaps_modelled"] is False
    assert row.championship["team"]["points"] is None
    assert row.cutoff_utc == T0


def test_constraints_reject_bad_team_decisions(season: Engine) -> None:
    row: dict[str, Any] = {
        "event_id": "2025-01",
        "lap": 10,
        "team_id": "y",
        "driver_1_id": "d2",
        "driver_2_id": "d3",
        "track_status": "green",
        "coordinated": True,
        "kind": "staggered",
        "action_1": "pit now for hard",
        "action_2": "stay out",
        "team_points": 12.0,
        "gain": 0.3,
        "gain_se": 0.05,
        "change_1": -0.1,
        "change_2": 0.4,
        "driver_limit": 0.5,
        "options": [],
        "sensitivity": [],
        "championship": {},
        "model_versions": {},
        "engine_version": 2,
        "iterations": 10,
        "seed": 1,
        "assumptions": {},
        "cutoff_utc": T0,
        "code_version": "test",
        "created_at": T0,
    }
    for bad in (
        {"driver_2_id": "d2"},
        {"change_1": -0.6},
        {"gain": -0.1},
        {"coordinated": False},
        {"team_id": "nobody"},
    ):
        values = {**row, **bad, "team_evaluation_id": uuid4()}
        with pytest.raises(IntegrityError), season.begin() as conn:
            conn.execute(insert(schema.team_evaluation).values(**values))
    with season.begin() as conn:
        conn.execute(insert(schema.team_evaluation).values(**row, team_evaluation_id=uuid4()))
