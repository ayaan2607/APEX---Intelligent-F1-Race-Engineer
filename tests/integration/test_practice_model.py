"""Practice model: loading from the timing tables, training, registration and priors."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import polars as pl
import pytest
from sqlalchemy import Engine, insert, update

from apex.core.clock import ManualClock
from apex.domain.enums import EventFormat, Provider, SessionLifecycle
from apex.models import practice_data as pdata
from apex.models.practice_registry import (
    SESSION_TYPES,
    PracticeConfig,
    load_practice_model,
    train_practice_model,
    weekend_inputs,
)
from apex.models.race_data import load_strategies
from apex.models.registry import model_versions
from apex.storage import schema
from tests.integration.test_tyre_model import engine as tyre_engine  # noqa: F401
from tests.unit.models import practice_synthetic as syn

pytestmark = pytest.mark.integration

SEASONS = (2023, 2024)
CONFIG = PracticeConfig(seasons=SEASONS, selection_seasons=(2023,), test_seasons=(2024,), folds=3)


@pytest.fixture
def engine(tyre_engine: Engine) -> Engine:  # noqa: F811
    return tyre_engine


def _seed(engine: Engine, laps: pl.DataFrame) -> None:
    run = uuid4()
    prov: dict[str, Any] = {"source_provider": Provider.MANUAL.value, "ingestion_run_id": run}
    with engine.begin() as conn:
        conn.execute(
            insert(schema.ingestion_run).values(
                run_id=run,
                pipeline="test",
                code_version="test",
                started_at=datetime(2026, 12, 15, tzinfo=UTC),
                status="running",
            )
        )
        for circuit in syn.CIRCUITS:
            conn.execute(insert(schema.circuit).values(circuit_id=circuit, name=circuit, **prov))
        for d in range(syn.DRIVERS):
            conn.execute(
                insert(schema.driver).values(
                    driver_id=f"driver_{d}", given_name="Test", family_name=f"Driver {d}", **prov
                )
            )
        for t in range(syn.DRIVERS // 2):
            conn.execute(
                insert(schema.team).values(
                    team_id=f"team_{t}", name=f"Team {t}", lineage_id=f"team_{t}", **prov
                )
            )
        for season in SEASONS:
            conn.execute(insert(schema.season).values(year=season, **prov))
        events = laps.select("event_id", "season", "round", "circuit_id").unique().sort("event_id")
        for event_id, season, race, circuit in events.iter_rows():
            conn.execute(
                insert(schema.event).values(
                    event_id=event_id,
                    year=season,
                    round=race,
                    name=f"Race {race}",
                    circuit_id=circuit,
                    format=EventFormat.CONVENTIONAL.value,
                    **prov,
                )
            )
        sessions = laps.select("session_id", "event_id", "session_type", "session_start").unique()
        for session_id, event_id, session_type, start in sessions.sort("session_id").iter_rows():
            conn.execute(
                insert(schema.session).values(
                    session_id=session_id,
                    event_id=event_id,
                    session_type=session_type,
                    lifecycle=SessionLifecycle.COMPLETED.value,
                    start_utc=start,
                    **prov,
                )
            )
        entries = laps.select("session_id", "driver_id", "team_id").unique()
        conn.execute(
            insert(schema.session_entry),
            [
                {
                    "session_id": s,
                    "driver_id": d,
                    "team_id": t,
                    "car_number": int(d.split("_")[1]) + 1,
                    **prov,
                }
                for s, d, t in entries.iter_rows()
            ],
        )
        stints = laps.select(
            "session_id",
            "driver_id",
            "stint_number",
            "compound",
            "stint_lap_start",
            "stint_lap_end",
            "tyre_age_at_start",
        ).unique()
        conn.execute(
            insert(schema.stint),
            [
                {
                    "session_id": s,
                    "driver_id": d,
                    "stint_number": n,
                    "compound_raw": c.upper(),
                    "compound": c,
                    "lap_start": a,
                    "lap_end": b,
                    "tyre_age_at_start": age,
                    **prov,
                }
                for s, d, n, c, a, b, age in stints.iter_rows()
            ],
        )
        conn.execute(
            insert(schema.lap),
            [
                {
                    "session_id": row["session_id"],
                    "driver_id": row["driver_id"],
                    "lap_number": row["lap"],
                    "lap_time_s": row["y"],
                    "is_pit_out_lap": row["is_pit_out_lap"],
                    **prov,
                }
                for row in laps.iter_rows(named=True)
            ],
        )


def test_loader_reads_laps_with_stints_and_teams(engine: Engine) -> None:
    laps = syn.session_laps(seasons=SEASONS)
    _seed(engine, laps)
    loaded = pdata.load_session_laps(engine, SEASONS, SESSION_TYPES)
    assert loaded.height == laps.height
    assert loaded["team_id"].null_count() == 0
    assert loaded["compound"].null_count() == 0
    expected = laps.sort("session_id", "driver_id", "lap")["tyre_age"]
    assert (
        loaded.sort("session_id", "driver_id", "lap")["tyre_age"].to_list() == expected.to_list()
    )


def test_race_stints_dated_one_lap_early_are_read_as_if_right(engine: Engine) -> None:
    """Both readers of ``timing.stint`` correct it; practice stints are left alone."""
    _seed(engine, syn.session_laps(seasons=SEASONS))
    laps = pdata.load_session_laps(engine, SEASONS, SESSION_TYPES)
    plans = load_strategies(engine, SEASONS)
    stint = schema.stint
    race = stint.c.session_id.like("%-R")
    with engine.begin() as conn:
        conn.execute(
            update(stint)
            .where(race, stint.c.stint_number == 2)
            .values(lap_start=stint.c.lap_start - 1)
        )
        conn.execute(
            update(stint)
            .where(race, stint.c.stint_number == 1)
            .values(lap_end=stint.c.lap_end - 1)
        )
    assert pdata.load_session_laps(engine, SEASONS, SESSION_TYPES).equals(laps)
    assert load_strategies(engine, SEASONS).equals(plans)
    stops = plans.filter(pl.col("stop") == 1)
    assert stops.height > 0
    assert stops["inferred"].all()
    assert stops["compound"].unique().item() == "hard"

    with engine.begin() as conn:
        conn.execute(
            update(stint)
            .where(stint.c.session_id.like("%-FP2"))
            .values(lap_start=stint.c.lap_start + 1)
        )
    moved = pdata.load_session_laps(engine, SEASONS, SESSION_TYPES)
    assert not moved.filter(pl.col("session_type") == "FP2").equals(
        laps.filter(pl.col("session_type") == "FP2")
    )


def test_train_once_reload_and_weekend_priors(engine: Engine, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _seed(engine, syn.session_laps(seasons=SEASONS))
    clock = ManualClock(datetime(2026, 12, 15, 12, tzinfo=UTC))
    messages: list[str] = []

    result = train_practice_model(engine, data_dir, CONFIG, "abc123", clock, log=messages.append)
    assert result.created
    assert result.version == 1
    row = model_versions(engine, "practice")[0]
    assert row["feature_set"] is None
    assert row["metrics"]["headline"]["metric"] == "pace MAE (s)"
    assert row["mlflow_run_id"]

    again = train_practice_model(engine, data_dir, CONFIG, "abc123", clock, use_mlflow=False)
    assert not again.created
    assert len(model_versions(engine, "practice")) == 1

    model = load_practice_model(engine, data_dir)
    inputs = weekend_inputs(engine, "2024-03", model)
    assert inputs.circuit_id == "gamma"
    assert len(inputs.drivers) == syn.DRIVERS
    assert all(d.form is not None and d.quali is not None for d in inputs.drivers)
    assert all(d.longrun_laps == 10 for d in inputs.drivers)
    assert inputs.practice_wear["medium"][1] == 10 * syn.DRIVERS
    priors = model.weekend_priors(
        inputs.event_id, inputs.circuit_id, inputs.drivers, inputs.practice_wear
    )
    order = sorted(priors.drivers, key=lambda d: d.pace_pct.estimate)
    assert order[0].driver_id in {"driver_0", "driver_1"}
    assert order[-1].driver_id in {"driver_6", "driver_7"}

    # The weekend's own race cannot change its priors.
    with engine.begin() as conn:
        conn.execute(
            update(schema.lap)
            .where(schema.lap.c.session_id == "2024-03-R")
            .values(lap_time_s=schema.lap.c.lap_time_s + 3.0)
        )
    assert weekend_inputs(engine, "2024-03", model) == inputs

    (data_dir / "models/practice/v1/model.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="registered hash"):
        load_practice_model(engine, data_dir)
    with pytest.raises(LookupError):
        load_practice_model(engine, data_dir, version=2)
    with pytest.raises(LookupError, match="no race session"):
        weekend_inputs(engine, "2030-01", model)
