"""Auxiliary models: loading from the timing tables, training and registration."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import polars as pl
import pytest
from sqlalchemy import Engine, insert

from apex.core.clock import ManualClock
from apex.domain.enums import EventFormat, Provider, SessionLifecycle
from apex.features import laps as lap_features
from apex.models import aux_data
from apex.models.aux_registry import AuxConfig, load_aux_model, train_aux_models
from apex.models.protocols import HazardQuery, PassQuery, WeatherQuery
from apex.models.registry import format_model_versions, model_versions
from apex.storage import schema
from tests.integration.test_tyre_model import engine as tyre_engine  # noqa: F401
from tests.unit.models import synthetic

pytestmark = pytest.mark.integration

SEASONS = (2023, 2024)
RACES = 6
CIRCUITS = ("alpha", "beta", "gamma")
CONFIG = AuxConfig(
    pit_seasons=SEASONS,
    seasons=SEASONS,
    selection_seasons=(2023,),
    test_seasons=(2024,),
    folds=2,
    pit_specs={"global": {"kind": "global"}, "circuit_r0.7": {"kind": "circuit"}},
)


@pytest.fixture
def engine(tyre_engine: Engine) -> Engine:  # noqa: F811
    return tyre_engine


def _start(session_id: str) -> datetime:
    season, race = int(session_id[:4]), int(session_id[5:7])
    return datetime(season, 3, 1, 15, tzinfo=UTC) + timedelta(days=14 * race)


def _features(season: int) -> pl.DataFrame:
    """Eight cars; drivers 2 and 3 swap places after lap 10 (one pass per race)."""
    frame = synthetic.features(races=RACES, circuits=CIRCUITS, season=season, drivers=8, noise=0.1)
    swapped = pl.col("lap") > 10
    order = (
        pl.when(swapped & (pl.col("driver_id") == "driver_2"))
        .then(4)
        .when(swapped & (pl.col("driver_id") == "driver_3"))
        .then(3)
        .otherwise(pl.col("order_at_line"))
    )
    elapsed = (
        pl.col("target_lap_time_ms").cum_sum().over("session_id", "driver_id", order_by="lap")
        - pl.col("target_lap_time_ms")
        + 95_000
    )
    return frame.with_columns(
        order_at_line=order,
        interval_to_ahead_at_line_ms=pl.when(pl.col("driver_id") == "driver_0")
        .then(None)
        .otherwise(900),
        laps_down_at_line=pl.lit(0),
        rainfall=pl.lit(False),
        cutoff_utc=pl.col("session_id").map_elements(_start, return_dtype=pl.Datetime("us", "UTC"))
        + pl.duration(milliseconds=elapsed),
    )


def _write_features(data_dir: Path) -> dict[int, pl.DataFrame]:
    frames = {}
    for season in SEASONS:
        frame = _features(season)
        frames[season] = frame
        for (session_id,), part in frame.group_by("session_id"):
            path = (
                data_dir
                / "processed/features"
                / lap_features.FEATURE_SET
                / f"v{lap_features.VERSION}"
                / f"season={season}/session_id={session_id}/data.parquet"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            part.sort("driver_id", "lap").write_parquet(path)
    return frames


def _seed(engine: Engine, frames: dict[int, pl.DataFrame]) -> None:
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
        for circuit in CIRCUITS:
            conn.execute(insert(schema.circuit).values(circuit_id=circuit, name=circuit, **prov))
        for d in range(8):
            conn.execute(
                insert(schema.driver).values(
                    driver_id=f"driver_{d}", given_name="Test", family_name=f"Driver {d}", **prov
                )
            )
        for season, frame in frames.items():
            conn.execute(insert(schema.season).values(year=season, **prov))
            for r in range(RACES):
                event_id = f"{season}-{r + 1:02d}"
                session_id = f"{event_id}-R"
                start = _start(session_id)
                conn.execute(
                    insert(schema.event).values(
                        event_id=event_id,
                        year=season,
                        round=r + 1,
                        name=f"Race {r + 1}",
                        circuit_id=CIRCUITS[r % len(CIRCUITS)],
                        format=EventFormat.CONVENTIONAL.value,
                        **prov,
                    )
                )
                conn.execute(
                    insert(schema.session).values(
                        session_id=session_id,
                        event_id=event_id,
                        session_type="R",
                        lifecycle=SessionLifecycle.COMPLETED.value,
                        **prov,
                    )
                )
                race = frame.filter(pl.col("session_id") == session_id)
                laps = [
                    {
                        "session_id": session_id,
                        "driver_id": row["driver_id"],
                        "lap_number": row["lap"],
                        "lap_time_s": row["target_lap_time_ms"] / 1000,
                        **prov,
                    }
                    for row in race.iter_rows(named=True)
                ]
                laps += [
                    {
                        "session_id": session_id,
                        "driver_id": f"driver_{d}",
                        "lap_number": 1,
                        "lap_time_s": 95.0,
                        **prov,
                    }
                    for d in range(8)
                ]
                conn.execute(insert(schema.lap), laps)
                stops = race.filter(pl.col("label_is_pit_in_lap"))
                conn.execute(
                    insert(schema.pit_stop),
                    [
                        {
                            "session_id": session_id,
                            "driver_id": row["driver_id"],
                            "time_utc": start + timedelta(minutes=row["lap"] * 1.5),
                            "lap_number": row["lap"],
                            "lane_s": 20.0,
                            **prov,
                        }
                        for row in stops.iter_rows(named=True)
                    ],
                )
                if r % 2 == 0:
                    conn.execute(
                        insert(schema.race_control_message).values(
                            message_id=uuid4(),
                            session_id=session_id,
                            time_utc=start + timedelta(minutes=20 + r),
                            category="SafetyCar",
                            lap_number=15 + r,
                            message="SAFETY CAR DEPLOYED",
                            **prov,
                        )
                    )
                conn.execute(
                    insert(schema.weather_sample),
                    [
                        {
                            "session_id": session_id,
                            "time_utc": start + timedelta(minutes=m),
                            "air_temp_c": 25.0,
                            "track_temp_c": 45.0 - 0.05 * m,
                            "humidity_pct": 85.0 if r == 1 and m > 40 else 50.0,
                            "pressure_mbar": 1010.0,
                            "rainfall": 1 if r == 1 and m > 50 else 0,
                            "wind_speed_ms": 1.0,
                            **prov,
                        }
                        for m in range(-10, 100)
                    ],
                )


def test_loaders_read_the_timing_tables(engine: Engine, tmp_path: Path) -> None:
    frames = _write_features(tmp_path / "data")
    _seed(engine, frames)
    laps = aux_data.load_laps(engine, (2023,))
    assert laps.height == frames[2023].height + RACES * 8
    assert set(laps.columns) == {"session_id", "circuit_id", "season", "driver_id", "lap", "y"}
    pits = aux_data.load_pit_stops(engine, (2024,))
    assert pits.height == frames[2024].filter(pl.col("label_is_pit_in_lap")).height
    weather = aux_data.load_weather(engine, (2023,))
    assert weather["rainfall"].dtype == pl.Boolean
    assert weather.filter(pl.col("rainfall")).height == 49
    messages = aux_data.load_race_control(engine, (2023, 2024))
    assert messages.height == 6
    assert aux_data.load_laps(engine, (2019,)).height == 0


def test_train_registers_four_models_once_and_reloads(engine: Engine, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    _seed(engine, _write_features(data_dir))
    clock = ManualClock(datetime(2026, 12, 15, 12, tzinfo=UTC))
    messages: list[str] = []

    result = train_aux_models(engine, data_dir, CONFIG, "abc123", clock, log=messages.append)
    assert result.versions == {"pit_loss": 1, "safety_car": 1, "overtake": 1, "weather": 1}
    assert all(result.created.values())
    rows = {name: model_versions(engine, name)[0] for name in result.versions}
    assert rows["pit_loss"]["feature_set"] is None
    assert rows["weather"]["feature_set"] is None
    assert rows["overtake"]["feature_set"] == lap_features.FEATURE_SET
    assert all(r["mlflow_run_id"] for r in rows.values())
    assert "headline" in rows["overtake"]["metrics"]
    table = format_model_versions(list(rows.values()))
    for name in result.versions:
        assert name in table

    again = train_aux_models(engine, data_dir, CONFIG, "abc123", clock, use_mlflow=False)
    assert not any(again.created.values())
    assert len(model_versions(engine, "weather")) == 1

    pit = load_aux_model(engine, data_dir, "pit_loss")
    hazard = load_aux_model(engine, data_dir, "safety_car")
    passes = load_aux_model(engine, data_dir, "overtake")
    station = load_aux_model(engine, data_dir, "weather")
    estimate = pit.pit_loss("alpha", neutralised=False)  # type: ignore[union-attr]
    assert estimate.circuit_known
    assert estimate.mean_s > 0
    risk = hazard.deployment(HazardQuery("beta", lap=20, total_laps=40))  # type: ignore[union-attr]
    assert 0 < risk.any < 1
    chance = passes.pass_probability(PassQuery("gamma", lap=12, gap_s=0.9))  # type: ignore[union-attr]
    assert 0 < chance < 1
    forecast = station.forecast(  # type: ignore[union-attr]
        WeatherQuery("alpha", track_temp_c=40.0, air_temp_c=25.0, humidity_pct=50.0), 10
    )
    assert forecast.track_temp_c < 40.0  # tracks cool in every synthetic race

    (data_dir / "models/weather/v1/model.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="registered hash"):
        load_aux_model(engine, data_dir, "weather")
    with pytest.raises(LookupError):
        load_aux_model(engine, data_dir, "pit_loss", version=2)
    with pytest.raises(ValueError, match="unknown auxiliary model"):
        load_aux_model(engine, data_dir, "tyre")
