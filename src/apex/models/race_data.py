"""Race inputs and outcomes for the start model and the race simulator (Milestone 12).

From the timing tables: starting grids, classified results, pit stops with the
compound fitted at each stop, and retirement counts; from the lap feature store:
the order and gaps after lap 1 (the order at the line on lap 2 rows) and the
neutralised laps after each safety-car or VSC deployment.

The OpenF1 starting grid is the qualifying classification; grid penalties and pit
lane starts are not applied to it (decision S1).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine, and_, select

from apex.storage.schema import event, pit_stop, session, session_result, starting_grid, stint

RACE_POINTS = (25, 18, 15, 12, 10, 8, 6, 4, 2, 1)


def _rows(engine: Engine, query: Any, schema: dict[str, Any]) -> pl.DataFrame:
    with engine.connect() as conn:
        rows = [dict(zip(schema, r, strict=True)) for r in conn.execute(query)]
    return pl.DataFrame(rows, schema=schema)


def load_grids(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Starting grids of races: ``event_id, driver_id, grid, pole_s``.

    ``pole_s`` is the fastest qualifying lap of the grid (known before the race).
    """
    s, e, g = session, event, starting_grid
    query = (
        select(s.c.event_id, g.c.driver_id, g.c.position, g.c.qualifying_lap_s)
        .select_from(g)
        .join(s, s.c.session_id == g.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(e.c.year.in_(list(seasons)), s.c.session_type == "Q")
    )
    frame = _rows(
        engine,
        query,
        {"event_id": pl.String, "driver_id": pl.String, "grid": pl.Int64, "q_s": pl.Float64},
    )
    return (
        frame.drop_nulls("grid")
        .with_columns(pole_s=pl.col("q_s").min().over("event_id"))
        .drop("q_s")
        .sort("event_id", "grid")
    )


def load_results(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Classified race results.

    Returns:
        ``event_id, season, round, circuit_id, race_start, driver_id, position``
        (null when not classified), ``dnf``, ``laps`` (completed), ``duration_s``
        (race time of the winner; others as stored) and ``race_laps`` (the winner's laps).
    """
    s, e, r = session, event, session_result
    query = (
        select(
            s.c.event_id,
            e.c.year,
            e.c.round,
            e.c.circuit_id,
            s.c.start_utc,
            r.c.driver_id,
            r.c.position,
            r.c.dnf,
            r.c.number_of_laps,
            r.c.duration_s,
        )
        .select_from(r)
        .join(s, s.c.session_id == r.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(e.c.year.in_(list(seasons)), s.c.session_type == "R")
    )
    frame = _rows(
        engine,
        query,
        {
            "event_id": pl.String,
            "season": pl.Int64,
            "round": pl.Int64,
            "circuit_id": pl.String,
            "race_start": pl.Datetime("us", "UTC"),
            "driver_id": pl.String,
            "position": pl.Int64,
            "dnf": pl.Boolean,
            "laps": pl.Int64,
            "duration_s": pl.Float64,
        },
    )
    return frame.with_columns(
        dnf=pl.col("dnf").fill_null(False),
        race_laps=pl.col("laps").max().over("event_id"),
    ).sort("event_id", "position", nulls_last=True)


def load_strategies(engine: Engine, seasons: Sequence[int]) -> pl.DataFrame:
    """Actual race strategies: the starting compound and every stop.

    Returns:
        ``event_id, driver_id, stop`` (0 = the start), ``lap`` (in-lap; 0 for the
        start), ``compound`` fitted (dry compounds; null when unknown) and
        ``inferred``.

    OpenF1 has no pit records at all for the first six races of 2023. There the
    stops are inferred from the stints (a stint starting on lap L + 1 means a stop on
    lap L) and flagged ``inferred``; otherwise those cars would seem never to stop.
    """
    s, e, st, ps = session, event, stint, pit_stop
    stints = _rows(
        engine,
        select(s.c.event_id, st.c.driver_id, st.c.lap_start, st.c.compound)
        .select_from(st)
        .join(s, s.c.session_id == st.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(e.c.year.in_(list(seasons)), s.c.session_type == "R"),
        {
            "event_id": pl.String,
            "driver_id": pl.String,
            "lap_start": pl.Int64,
            "compound": pl.String,
        },
    ).drop_nulls("lap_start")
    stops = _rows(
        engine,
        select(s.c.event_id, ps.c.driver_id, ps.c.lap_number)
        .select_from(ps)
        .join(s, s.c.session_id == ps.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(
            and_(
                e.c.year.in_(list(seasons)), s.c.session_type == "R", ps.c.lap_number.is_not(None)
            )
        ),
        {"event_id": pl.String, "driver_id": pl.String, "lap": pl.Int64},
    ).unique()
    first = (
        stints.sort("lap_start")
        .group_by("event_id", "driver_id")
        .agg(pl.col("compound").first())
        .with_columns(lap=pl.lit(0, dtype=pl.Int64))
    )
    fitted = fitted_stops(stints, stops)
    plan = pl.concat(
        [
            first.select("event_id", "driver_id", "lap", "compound", inferred=pl.lit(False)),
            fitted,
        ]
    ).sort("event_id", "driver_id", "lap")
    return plan.with_columns(stop=pl.int_range(pl.len()).over("event_id", "driver_id")).select(
        "event_id", "driver_id", "stop", "lap", "compound", "inferred"
    )


def fitted_stops(stints: pl.DataFrame, stops: pl.DataFrame) -> pl.DataFrame:
    """Each stop with the compound fitted: ``event_id, driver_id, lap, compound, inferred``.

    The compound of a stop on lap L is that of the stint starting on lap L + 1. In
    some races OpenF1's stints start a lap early or late, so a start within one lap of
    that also counts. Races without any pit record take their stops from the stints.

    Stops on consecutive laps count once, with the compound of the last of them: the
    field driving through the pit lane behind a safety car is recorded as a stop and a
    one-lap stint each time.
    """
    missing = set(stints["event_id"].to_list()) - set(stops["event_id"].to_list())
    inferred = stints.filter(
        pl.col("event_id").is_in(list(missing)) & (pl.col("lap_start") > 1)
    ).select("event_id", "driver_id", (pl.col("lap_start") - 1).alias("lap"))
    every = pl.concat(
        [
            stops.select("event_id", "driver_id", "lap", inferred=pl.lit(False)),
            inferred.with_columns(inferred=pl.lit(True)),
        ]
    )
    key = ["event_id", "driver_id", "lap"]
    nearest = (
        every.select(key)
        .join(stints.filter(pl.col("lap_start") > 1), on=["event_id", "driver_id"])
        .with_columns(off=(pl.col("lap_start") - pl.col("lap") - 1).abs())
        .filter(pl.col("off") <= 1)
        .sort("off", "lap_start")
        .unique(key, keep="first", maintain_order=True)
        .select(*key, "compound")
    )
    car = ["event_id", "driver_id"]
    joined = every.unique(key).join(nearest, on=key, how="left").sort(key)
    new_run = (pl.col("lap") - pl.col("lap").shift(1).over(car)).fill_null(99) > 1
    return (
        joined.with_columns(run=new_run.cum_sum())
        .group_by(*car, "run", maintain_order=True)
        .agg(
            pl.col("lap").first(),
            pl.col("compound").drop_nulls().last(),
            pl.col("inferred").first(),
        )
        .select("event_id", "driver_id", "lap", "compound", "inferred")
    )


def lap_one(features: pl.DataFrame) -> pl.DataFrame:
    """Order and gap to the leader after lap 1 (lap 2 feature rows).

    Returns:
        ``event_id, driver_id, lap1_position, lap1_gap_s``.
    """
    return (
        features.filter((pl.col("lap") == 2) & (pl.col("session_type") == "R"))
        .select(
            pl.col("session_id").str.slice(0, 7).alias("event_id"),
            "driver_id",
            pl.col("order_at_line").alias("lap1_position"),
            (pl.col("gap_to_leader_at_line_ms") / 1000.0).alias("lap1_gap_s"),
        )
        .sort("event_id", "lap1_position")
    )


def neutral_periods(hazard: pl.DataFrame) -> pl.DataFrame:
    """Length of each deployment: laps that start neutralised after it.

    Args:
        hazard: :func:`apex.models.safety_car.hazard_laps` rows.

    Returns:
        ``session_id, lap, event, laps`` (laps starting neutralised from the next lap).
    """
    rows = []
    for (session_id,), race in hazard.sort("lap").group_by("session_id", maintain_order=True):
        laps = race["lap"].to_list()
        risk = race["at_risk"].to_list()
        events = race["event"].to_list()
        for i, kind in enumerate(events):
            if kind is None:
                continue
            n = 0
            for j in range(i + 1, len(laps)):
                if risk[j]:
                    break
                n += 1
            rows.append({"session_id": session_id, "lap": laps[i], "event": kind, "laps": n})
    return pl.DataFrame(
        rows,
        schema={"session_id": pl.String, "lap": pl.Int64, "event": pl.String, "laps": pl.Int64},
    )


def retirement_rates(results: pl.DataFrame) -> dict[str, float]:
    """Retirement probability on lap 1 and per later lap (car-laps of the given races)."""
    dnf = results.filter(pl.col("dnf"))
    starters = results.height
    lap1 = int((dnf["laps"].fill_null(0) == 0).sum())
    later = int((dnf["laps"].fill_null(0) > 0).sum())
    car_laps = float(results["laps"].fill_null(0).clip(1, None).sum())
    return {
        "lap_1": lap1 / starters if starters else 0.0,
        "per_lap": later / car_laps if car_laps else 0.0,
        "starters": float(starters),
        "retirements": float(dnf.height),
    }


def points(position: np.ndarray) -> np.ndarray:
    """Championship points for finishing positions (1-based; 0 or more for none)."""
    table = np.zeros(max(int(np.max(position, initial=0)) + 1, len(RACE_POINTS) + 1))
    table[1 : len(RACE_POINTS) + 1] = RACE_POINTS
    return np.asarray(table[np.clip(position, 0, table.size - 1)], dtype=np.float64)


__all__ = [
    "RACE_POINTS",
    "lap_one",
    "load_grids",
    "load_results",
    "load_strategies",
    "neutral_periods",
    "points",
    "retirement_rates",
]
