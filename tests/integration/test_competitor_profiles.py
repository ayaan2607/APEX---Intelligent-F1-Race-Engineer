"""Storing competitor profiles (scratch database)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, insert, select
from sqlalchemy.exc import IntegrityError

from apex.intelligence.competitor_runs import CompetitorContext, LapProfiles, store_profiles
from apex.simulation.snapshot import RaceSnapshot
from apex.storage import schema
from apex.strategy.pit_window import WindowConfig
from tests.integration.test_pit_windows import T0, _Clock, _context
from tests.integration.test_pit_windows import engine as engine
from tests.unit.intelligence.test_competitors import _profiles, _race

pytestmark = pytest.mark.integration


def test_profiles_are_stored_with_kinds_apart(engine: Engine) -> None:
    profiles = _profiles(_race())
    snapshot = RaceSnapshot("2025-01-R", "test", 12, 40, "green", 35.0, (), cutoff_utc=T0)
    ctx = CompetitorContext(
        window=_context(),
        forecaster=None,  # type: ignore[arg-type]
        pace_model=None,  # type: ignore[arg-type]
        detector=None,  # type: ignore[arg-type]
        versions={"stop_policy": "v1"},
    )
    found = [LapProfiles(12, profiles, snapshot), LapProfiles(13, skipped="red flag")]
    stored = store_profiles(engine, "2025-01", found, ctx, WindowConfig(), "test", _Clock())
    assert stored == len(profiles) == 4
    with engine.connect() as conn:
        rows = conn.execute(
            select(schema.competitor_profile).order_by(schema.competitor_profile.c.position)
        ).all()
    first = rows[0]
    assert (first.focus_driver_id, first.driver_id, first.lap) == ("d2", "d0", 12)
    assert first.cutoff_utc == T0
    assert first.model_versions == {"stop_policy": "v1"}
    assert first.facts["gap_to_focus_s"] == -4.0
    assert "pace_vs_focus_s" in first.inferences
    assert first.p_stop_5 == first.predictions["stop_within"]["5"]
    assert "engine_mode" in first.unknown
    assert first.assumptions["dry_only"] is True


def test_constraints_reject_bad_profiles(engine: Engine) -> None:
    row: dict[str, Any] = {
        "event_id": "2025-01",
        "lap": 10,
        "focus_driver_id": "d1",
        "driver_id": "d2",
        "position": 3,
        "track_status": "green",
        "p_stop_5": 0.4,
        "facts": {},
        "inferences": {},
        "predictions": {},
        "unknown": {},
        "model_versions": {},
        "assumptions": {},
        "cutoff_utc": T0,
        "code_version": "test",
        "created_at": T0,
    }
    for bad in (
        {"lap": 0},
        {"position": 0},
        {"driver_id": "d1"},
        {"p_stop_5": 1.1},
        {"next_stop_lap": 10},
        {"driver_id": "nobody"},
    ):
        values = {**row, **bad, "competitor_profile_id": uuid4()}
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(insert(schema.competitor_profile).values(**values))
    with engine.begin() as conn:
        conn.execute(
            insert(schema.competitor_profile).values(**row, competitor_profile_id=uuid4())
        )
