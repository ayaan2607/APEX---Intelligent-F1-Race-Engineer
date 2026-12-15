"""Data for the auxiliary models (Milestone 10), read from the timing tables.

Laps and pit stops cover 2018-2025 (Jolpica before 2023, OpenF1 from 2023);
race-control messages and weather samples cover 2023 onwards. Every frame carries
``session_id``, ``circuit_id`` and ``season``; race sessions only.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import polars as pl
from sqlalchemy import Engine, Select, select

from apex.storage.schema import (
    event,
    lap,
    pit_stop,
    race_control_message,
    session,
    session_entry,
    weather_sample,
)

NEUTRAL_RATIO = 1.15
"""A lap is neutralised when the field's median time exceeds this ratio of the race's
typical lap (median of the field medians, lap 1 excluded)."""
MIN_FIELD = 5


def _frame(engine: Engine, query: Select[Any], schema: dict[str, Any]) -> pl.DataFrame:
    with engine.connect() as conn:
        result = conn.execute(query)
        rows = [dict(zip(schema, row, strict=True)) for row in result]
    return pl.DataFrame(rows, schema=schema)


def _races(seasons: Sequence[int]) -> tuple[Any, ...]:
    s, e = session, event
    return (
        s.c.session_id,
        e.c.circuit_id,
        e.c.year,
    ), (s.c.session_type == "R") & e.c.year.in_(list(seasons))


def load_laps(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Race lap times: ``session_id, circuit_id, season, driver_id, lap, y``."""
    (sid, circuit, year), where = _races(seasons)
    query = (
        select(sid, circuit, year, lap.c.driver_id, lap.c.lap_number, lap.c.lap_time_s)
        .join(lap, lap.c.session_id == sid)
        .join(event, event.c.event_id == session.c.event_id)
        .where(where)
    )
    schema = {
        "session_id": pl.String,
        "circuit_id": pl.String,
        "season": pl.Int64,
        "driver_id": pl.String,
        "lap": pl.Int64,
        "y": pl.Float64,
    }
    return _frame(engine, query.select_from(session), schema).sort(
        "session_id", "driver_id", "lap"
    )


def load_pit_stops(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Race pit stops.

    Columns: ``session_id, circuit_id, season, driver_id, lap`` (the in-lap),
    ``lane_s`` and ``stationary_s`` (2024 onwards, partly).
    """
    (sid, circuit, year), where = _races(seasons)
    p = pit_stop
    query = (
        select(sid, circuit, year, p.c.driver_id, p.c.lap_number, p.c.lane_s, p.c.stationary_s)
        .select_from(session)
        .join(p, p.c.session_id == sid)
        .join(event, event.c.event_id == session.c.event_id)
        .where(where)
    )
    schema = {
        "session_id": pl.String,
        "circuit_id": pl.String,
        "season": pl.Int64,
        "driver_id": pl.String,
        "lap": pl.Int64,
        "lane_s": pl.Float64,
        "stationary_s": pl.Float64,
    }
    return _frame(engine, query, schema).sort("session_id", "driver_id", "lap")


def load_pit_exits(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Timed race pit stops with the team and the moment the car left the pits.

    Columns: ``session_id, driver_id, team_id, lap`` (the in-lap), ``lane_s``,
    ``exit_utc``. The provider's pit time is the exit (decision H2).
    """
    (sid, _, _), where = _races(seasons)
    p, s = pit_stop, session_entry
    query = (
        select(
            sid,
            p.c.driver_id,
            s.c.team_id,
            p.c.lap_number.label("lap"),
            p.c.lane_s,
            p.c.time_utc.label("exit_utc"),
        )
        .select_from(session)
        .join(p, p.c.session_id == sid)
        .join(s, (s.c.session_id == sid) & (s.c.driver_id == p.c.driver_id))
        .join(event, event.c.event_id == session.c.event_id)
        .where(where, p.c.lane_s.is_not(None), p.c.time_utc.is_not(None))
    )
    schema = {
        "session_id": pl.String,
        "driver_id": pl.String,
        "team_id": pl.String,
        "lap": pl.Int64,
        "lane_s": pl.Float64,
        "exit_utc": pl.Datetime("us", "UTC"),
    }
    return _frame(engine, query, schema).sort("session_id", "driver_id", "lap")


def load_race_control(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Race-control messages.

    Columns: ``session_id, circuit_id, season, time_utc, lap_number, category, flag,
    scope, message``.
    """
    (sid, circuit, year), where = _races(seasons)
    m = race_control_message
    query = (
        select(
            sid,
            circuit,
            year,
            m.c.time_utc,
            m.c.lap_number,
            m.c.category,
            m.c.flag,
            m.c.scope,
            m.c.message,
        )
        .select_from(session)
        .join(m, m.c.session_id == sid)
        .join(event, event.c.event_id == session.c.event_id)
        .where(where)
    )
    schema = {
        "session_id": pl.String,
        "circuit_id": pl.String,
        "season": pl.Int64,
        "time_utc": pl.Datetime("us", "UTC"),
        "lap_number": pl.Int64,
        "category": pl.String,
        "flag": pl.String,
        "scope": pl.String,
        "message": pl.String,
    }
    return _frame(engine, query, schema).sort("session_id", "time_utc")


def load_weather(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Race weather samples.

    Columns: ``session_id, circuit_id, season, time_utc, air_temp_c, track_temp_c,
    humidity_pct, pressure_mbar, rainfall, wind_speed_ms``; ``rainfall`` is true when
    the stored flag is positive and null when it is unknown.
    """
    (sid, circuit, year), where = _races(seasons)
    w = weather_sample
    query = (
        select(
            sid,
            circuit,
            year,
            w.c.time_utc,
            w.c.air_temp_c,
            w.c.track_temp_c,
            w.c.humidity_pct,
            w.c.pressure_mbar,
            w.c.rainfall,
            w.c.wind_speed_ms,
        )
        .select_from(session)
        .join(w, w.c.session_id == sid)
        .join(event, event.c.event_id == session.c.event_id)
        .where(where)
    )
    schema = {
        "session_id": pl.String,
        "circuit_id": pl.String,
        "season": pl.Int64,
        "time_utc": pl.Datetime("us", "UTC"),
        "air_temp_c": pl.Float64,
        "track_temp_c": pl.Float64,
        "humidity_pct": pl.Float64,
        "pressure_mbar": pl.Float64,
        "rainfall": pl.Int64,
        "wind_speed_ms": pl.Float64,
    }
    # Stored as a count-like flag (0/1); an unknown value stays unknown.
    frame = _frame(engine, query, schema).with_columns(rainfall=pl.col("rainfall") > 0)
    return frame.sort("session_id", "time_utc")


def neutralised_laps(laps: pl.DataFrame) -> pl.DataFrame:
    """Flag laps run slowly by the whole field (safety car, virtual safety car, red flag).

    Inferred from lap times alone, so it works for seasons without race-control
    messages: a lap is neutralised when at least :data:`MIN_FIELD` cars set a time
    and their median exceeds :data:`NEUTRAL_RATIO` times the race's typical lap.

    Returns:
        ``session_id, lap, field_median, neutral`` (lap 1 is never neutral).
    """
    field = (
        laps.filter(pl.col("y").is_not_null())
        .group_by("session_id", "lap")
        .agg(field_median=pl.col("y").median(), field_n=pl.len())
    )
    typical = (
        field.filter((pl.col("lap") > 1) & (pl.col("field_n") >= MIN_FIELD))
        .group_by("session_id")
        .agg(typical=pl.col("field_median").median())
    )
    return (
        field.join(typical, on="session_id", how="left")
        .with_columns(
            neutral=(pl.col("lap") > 1)
            & (pl.col("field_n") >= MIN_FIELD)
            & (pl.col("field_median") > NEUTRAL_RATIO * pl.col("typical"))
        )
        .select("session_id", "lap", "field_median", "neutral")
        .sort("session_id", "lap")
    )


__all__ = [
    "NEUTRAL_RATIO",
    "load_laps",
    "load_pit_stops",
    "load_race_control",
    "load_weather",
    "neutralised_laps",
]
