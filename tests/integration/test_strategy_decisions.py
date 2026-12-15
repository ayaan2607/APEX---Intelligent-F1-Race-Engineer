"""Registering the stop policy and storing pit decisions (scratch database)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from apex.models import stop_registry as registry
from apex.models.stop_policy import StopPolicy, stop_rows
from apex.simulation.snapshot import RaceSnapshot
from apex.storage import schema
from apex.strategy.decision_runs import DecisionContext, LapDecision, store_decisions
from apex.strategy.optimiser import Optimiser
from tests.integration.test_pit_windows import T0, _Clock, _context
from tests.integration.test_pit_windows import engine as engine
from tests.unit.models.test_stop_policy import features
from tests.unit.strategy.test_optimiser import CONFIG, setup

pytestmark = pytest.mark.integration


def test_stop_policy_registers_once_and_reloads(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = stop_rows(features(races=8))

    def load(*_: Any) -> Any:
        return rows

    monkeypatch.setattr(registry, "load_stop_rows", load)
    with pytest.raises(LookupError, match="no registered stop_policy"):
        registry.load_stop_policy(engine, tmp_path)
    config = registry.StopPolicyConfig(selection_seasons=(2023,), test_seasons=(2024,), folds=2)

    def train() -> registry.StopPolicyTrainResult:
        return registry.train_stop_policy(
            engine, tmp_path, config, "test", _Clock(), use_mlflow=False, log=lambda _: None
        )

    first, second = train(), train()
    assert (first.version, first.created) == (1, True)
    assert (second.version, second.created) == (1, False)
    assert first.report is not None
    model, version = registry.load_stop_policy(engine, tmp_path)
    assert version == 1
    assert model == StopPolicy(first.report["chosen"]).fit(rows)

    artefact = tmp_path / "models" / registry.NAME / "v1" / "model.json"
    artefact.write_text(artefact.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="does not match the registered hash"):
        registry.load_stop_policy(engine, tmp_path)


def test_decisions_are_stored_with_alternatives_and_versions(engine: Engine) -> None:
    decision = Optimiser(setup(), "d2", CONFIG).decide(False, ("clean air",))
    snapshot = RaceSnapshot("2025-01-R", "test", 10, 30, "green", 35.0, (), cutoff_utc=T0)
    found = [LapDecision(10, decision, snapshot), LapDecision(11, skipped="red flag")]
    ctx = DecisionContext(_context(), StopPolicy(), {"stop_policy": "v1"})
    assert store_decisions(engine, "2025-01", found, ctx, CONFIG, "test", _Clock()) == 1
    with engine.connect() as conn:
        row = conn.execute(select(schema.strategy_evaluation)).one()
    assert (row.driver_id, row.lap, row.position) == ("d2", 10, 3)
    assert row.action == decision.action
    assert row.context == ["clean air"]
    assert row.next_stop_lap == decision.chosen.plan[0][0]
    assert row.next_compound == decision.chosen.plan[0][1]
    assert len(row.options) == len(decision.options)
    assert len(row.sensitivity) == len(decision.sensitivity)
    assert row.cutoff_utc == T0
    assert row.model_versions == {"stop_policy": "v1"}
    assert row.assumptions["red_flags_modelled"] is False


def test_constraints_reject_bad_decisions(engine: Engine) -> None:
    row: dict[str, Any] = {
        "strategy_evaluation_id": uuid4(),
        "event_id": "2025-01",
        "lap": 10,
        "driver_id": "d1",
        "position": 3,
        "track_status": "green",
        "context": [],
        "action": "stay out to the flag",
        "expected_points": 10.0,
        "expected_position": 4.0,
        "p_gain": 0.2,
        "p_lose": 0.3,
        "worst_points": 2.0,
        "tied_options": 0,
        "options": [],
        "sensitivity": [],
        "model_versions": {},
        "engine_version": 1,
        "iterations": 10,
        "seed": 1,
        "assumptions": {},
        "cutoff_utc": T0,
        "code_version": "test",
        "created_at": T0,
    }
    for bad in (
        {"position": 0},
        {"next_stop_lap": 12},
        {"next_stop_lap": 10, "next_compound": "hard"},
        {"p_lose": 1.2},
        {"driver_id": "nobody"},
    ):
        values = {**row, **bad, "strategy_evaluation_id": uuid4()}
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(insert(schema.strategy_evaluation).values(**values))
    with engine.begin() as conn:
        conn.execute(insert(schema.strategy_evaluation).values(**row))
