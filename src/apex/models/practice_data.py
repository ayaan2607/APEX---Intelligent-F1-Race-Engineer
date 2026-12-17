"""Practice, qualifying and race data for the practice-intelligence model (M03).

Read from the timing tables (the feature store covers races only). Everything a
weekend's prior uses comes from sessions that end before its race starts; the race
itself only supplies targets (decision M1).

Race targets come from one fit per race on clean laps (:func:`race_fit`)::

    y = a[driver] + o[compound] + f * lap + w[compound] * tyre_age

``a`` minus the field's median ``a`` is the driver's relative race pace; ``w`` is
the compound's wear and ``f`` the fuel-and-track trend. Huber weights keep traffic
and mistakes from dominating.

Practice long runs (:func:`long_runs`): laps of one tyre set, the out-lap dropped,
cool-down laps dropped (slower than :data:`PLAUSIBLE_RATIO` times the session's
fastest lap), and the rest kept within ±:data:`RUN_BAND` of the set's median; at
least :data:`MIN_RUN_LAPS` of them. The band is around the run's own median, not
its fastest lap: teams often do a push lap on a set before a race-simulation run
several percent slower. Within a run tyre age and fuel burn both grow by one lap per lap, so the
run's slope is ``w + f``; the race fuel trend from earlier races is subtracted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import polars as pl
from sqlalchemy import Engine, and_, select

from apex.models.pace import huber_lstsq
from apex.storage.repositories.stints import load_stints
from apex.storage.schema import event, lap, session, session_entry

PRACTICE = ("FP1", "FP2", "FP3")
DRY = ("soft", "medium", "hard")
WET = ("intermediate", "wet")
WET_SESSION_SHARE = 0.05
WET_RACE_DRIVERS = 3
MAX_QUALI_GAP = 0.03
RUN_BAND = 0.02
PLAUSIBLE_RATIO = 1.10
MIN_RUN_LAPS = 5
RACE_WINDOW = 1.07
MIN_RACE_LAPS = 10
MIN_COMPOUND_LAPS = 30
FRESH_TYRE_AGE = 2


def load_session_laps(
    engine: Engine, seasons: Sequence[int], session_types: Sequence[str]
) -> pl.DataFrame:
    """Laps with their stint, team and event.

    Returns:
        ``session_id, event_id, session_type, season, round, circuit_id,
        session_start, driver_id, team_id, lap, y, is_pit_out_lap, stint_number,
        compound, stint_lap_start, stint_lap_end, tyre_age_at_start``; laps without a
        time are dropped. Race stints are dated like the events (:mod:`apex.domain.stints`).
    """
    s, e, la, se = session, event, lap, session_entry
    query = (
        select(
            la.c.session_id,
            s.c.event_id,
            s.c.session_type,
            e.c.year,
            e.c.round,
            e.c.circuit_id,
            s.c.start_utc,
            la.c.driver_id,
            se.c.team_id,
            la.c.lap_number,
            la.c.lap_time_s,
            la.c.is_pit_out_lap,
        )
        .select_from(la)
        .join(s, s.c.session_id == la.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .join(
            se,
            and_(se.c.session_id == la.c.session_id, se.c.driver_id == la.c.driver_id),
            isouter=True,
        )
        .where(
            e.c.year.in_(list(seasons)),
            s.c.session_type.in_(list(session_types)),
            la.c.lap_time_s.is_not(None),
        )
    )
    schema: dict[str, Any] = {
        "session_id": pl.String,
        "event_id": pl.String,
        "session_type": pl.String,
        "season": pl.Int64,
        "round": pl.Int64,
        "circuit_id": pl.String,
        "session_start": pl.Datetime("us", "UTC"),
        "driver_id": pl.String,
        "team_id": pl.String,
        "lap": pl.Int64,
        "y": pl.Float64,
        "is_pit_out_lap": pl.Boolean,
        "stint_number": pl.Int64,
        "compound": pl.String,
        "stint_lap_start": pl.Int64,
        "stint_lap_end": pl.Int64,
        "tyre_age_at_start": pl.Int64,
    }
    with engine.connect() as conn:
        laps = conn.execute(query).all()
        stints: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in load_stints(conn, seasons, session_types):
            stints.setdefault((row["session_id"], row["driver_id"]), []).append(row)
    names = ("stint_number", "compound", "lap_start", "lap_end", "tyre_age_at_start")
    rows = []
    for found in laps:
        on = _stint_of(stints.get((found.session_id, found.driver_id), []), found.lap_number)
        rows.append(dict(zip(schema, (*found, *(on.get(n) for n in names)), strict=True)))
    return with_tyre_age(pl.DataFrame(rows, schema=schema))


def _stint_of(stints: Sequence[Mapping[str, Any]], lap_number: int) -> Mapping[str, Any]:
    """The stint a lap belongs to: the later one if two records claim it."""
    for row in reversed(stints):
        first, last = row["lap_start"], row["lap_end"]
        if first is not None and last is not None and first <= lap_number <= last:
            return row
    return {}


def with_tyre_age(frame: pl.DataFrame) -> pl.DataFrame:
    """One row per lap, with ``tyre_age`` (laps on the set, unknown start age as 0).

    A lap can fall in two stint records at a boundary: the later stint is kept.
    """
    return (
        frame.sort("session_id", "driver_id", "lap", "stint_number", nulls_last=False)
        .unique(["session_id", "driver_id", "lap"], keep="last")
        .with_columns(
            tyre_age=(
                pl.col("tyre_age_at_start").fill_null(0)
                + pl.col("lap")
                - pl.col("stint_lap_start")
            )
        )
        .sort("session_id", "driver_id", "lap")
    )


def wet_sessions(laps: pl.DataFrame) -> list[str]:
    """Sessions run partly wet.

    At least :data:`WET_SESSION_SHARE` of laps on wet tyres, or (races) at least
    :data:`WET_RACE_DRIVERS` drivers on wet tyres at some point: a race that starts
    wet distorts the dry fit even when most laps are dry.
    """
    wet = pl.col("compound").is_in(WET).fill_null(False)
    share = laps.group_by("session_id", "session_type").agg(
        wet=wet.mean(), wet_drivers=pl.col("driver_id").filter(wet).n_unique()
    )
    flagged = share.filter(
        (pl.col("wet") >= WET_SESSION_SHARE)
        | ((pl.col("session_type") == "R") & (pl.col("wet_drivers") >= WET_RACE_DRIVERS))
    )
    return sorted(flagged["session_id"].to_list())


def race_clean_laps(laps: pl.DataFrame) -> pl.DataFrame:
    """Race laps usable for :func:`race_fit`.

    Dry compound, not lap 1, not an out-lap or the last lap of a stint (in-lap), and
    within :data:`RACE_WINDOW` of the driver's median (drops safety-car laps,
    pit laps that slipped through and incidents).
    """
    usable = laps.filter(
        pl.col("compound").is_in(DRY)
        & (pl.col("lap") > 1)
        & ~pl.col("is_pit_out_lap").fill_null(False)
        & (pl.col("lap") != pl.col("stint_lap_start"))
        & (pl.col("lap") != pl.col("stint_lap_end"))
    )
    return usable.filter(
        pl.col("y") <= RACE_WINDOW * pl.col("y").median().over("session_id", "driver_id")
    ).filter(pl.len().over("session_id", "driver_id") >= MIN_RACE_LAPS)


def race_fit(race: pl.DataFrame) -> dict[str, Any] | None:
    """Fit one race's driver levels, compound offsets and wear, and the fuel trend.

    Returns:
        ``drivers`` (driver -> level relative to the field median, s), ``wear`` and
        ``offset`` (compound -> s/lap, s relative to medium or the most used
        compound), ``laps`` per compound, ``fuel`` (s/lap) and ``median_lap``; None
        when the race has too few laps.
    """
    if race.height < 100:
        return None
    drivers = sorted(race["driver_id"].unique().to_list())
    compounds = [c for c in DRY if (race["compound"] == c).sum() > 0]
    base = "medium" if "medium" in compounds else compounds[0]
    others = [c for c in compounds if c != base]
    d_index = np.array([drivers.index(d) for d in race["driver_id"].to_list()])
    columns = [np.eye(len(drivers))[d_index]]
    comp = race["compound"].to_numpy()
    age = race["tyre_age"].to_numpy().astype(float)
    columns += [(comp == c).astype(float)[:, None] for c in others]
    columns.append(race["lap"].to_numpy().astype(float)[:, None])
    columns += [((comp == c) * age)[:, None] for c in compounds]
    x = np.hstack(columns)
    coef = huber_lstsq(x, race["y"].to_numpy().astype(float))
    levels = coef[: len(drivers)]
    offsets = dict.fromkeys([base], 0.0) | {
        c: float(coef[len(drivers) + i]) for i, c in enumerate(others)
    }
    fuel = float(coef[len(drivers) + len(others)])
    wear = {c: float(coef[len(drivers) + len(others) + 1 + i]) for i, c in enumerate(compounds)}
    counts = race.group_by("driver_id").len()
    return {
        "drivers": {d: float(v - np.median(levels)) for d, v in zip(drivers, levels, strict=True)},
        "driver_laps": dict(counts.iter_rows()),
        "wear": wear,
        "offset": offsets,
        "laps": {c: int((comp == c).sum()) for c in compounds},
        "fuel": fuel,
        "median_lap": float(np.median(race["y"].to_numpy())),
    }


def race_targets(race_laps: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Per-race fits as two tables.

    Returns:
        ``pace``: ``event_id, season, round, circuit_id, race_start, driver_id,
        team_id, rel_pace`` (fraction of the race's median lap), ``race_laps`` and
        ``median_lap``; ``tyres``: ``event_id, season, circuit_id, compound, wear,
        offset, laps, fuel``.
    """
    pace_rows, tyre_rows = [], []
    for (event_id,), race in race_laps.group_by("event_id", maintain_order=True):
        fit = race_fit(race)
        if fit is None:
            continue
        info = race.row(0, named=True)
        teams = dict(race.select("driver_id", "team_id").unique("driver_id").iter_rows())
        for driver, level in fit["drivers"].items():
            pace_rows.append(
                {
                    "event_id": event_id,
                    "season": info["season"],
                    "round": info["round"],
                    "circuit_id": info["circuit_id"],
                    "race_start": info["session_start"],
                    "driver_id": driver,
                    "team_id": teams.get(driver),
                    "rel_pace": level / fit["median_lap"],
                    "race_laps": fit["driver_laps"][driver],
                    "median_lap": fit["median_lap"],
                }
            )
        for compound, wear in fit["wear"].items():
            tyre_rows.append(
                {
                    "event_id": event_id,
                    "season": info["season"],
                    "circuit_id": info["circuit_id"],
                    "compound": compound,
                    "wear": wear,
                    "offset": fit["offset"][compound],
                    "laps": fit["laps"][compound],
                    "fuel": fit["fuel"],
                }
            )
    pace = pl.DataFrame(pace_rows).sort("race_start", "driver_id")
    tyres = pl.DataFrame(tyre_rows).sort("event_id", "compound")
    return pace, tyres


def long_runs(
    practice: pl.DataFrame, band: float = RUN_BAND, plausible: float = PLAUSIBLE_RATIO
) -> pl.DataFrame:
    """Long runs of dry practice sessions.

    Args:
        practice: Practice laps with stints.
        band: Half-width of the band around the set's median (fraction).
        plausible: Laps slower than this times the session's fastest lap are dropped.

    Returns:
        One row per run: ``session_id, event_id, session_type, driver_id, team_id,
        stint_number, compound, run_laps, median_s, slope, mean_age``. ``slope`` is the
        least-squares lap-time slope over the run (wear plus fuel burn).
    """
    laps = practice.filter(
        pl.col("compound").is_in(DRY)
        & ~pl.col("is_pit_out_lap").fill_null(False)
        & (pl.col("lap") != pl.col("stint_lap_start"))
        & pl.col("stint_number").is_not_null()
    )
    key = ["session_id", "driver_id", "stint_number"]
    pace = laps.filter(pl.col("y") <= plausible * pl.col("y").min().over("session_id"))
    deviation = (pl.col("y") / pl.col("y").median().over(key) - 1.0).abs()
    kept = pace.filter(deviation <= band)
    return (
        kept.group_by(key)
        .agg(
            pl.col("event_id").first(),
            pl.col("session_type").first(),
            pl.col("team_id").first(),
            pl.col("compound").first(),
            run_laps=pl.len(),
            median_s=pl.col("y").median(),
            slope=pl.cov("tyre_age", "y") / pl.col("tyre_age").var(),
            mean_age=pl.col("tyre_age").mean(),
        )
        .filter(pl.col("run_laps") >= MIN_RUN_LAPS)
        .sort("session_id", "driver_id", "stint_number")
    )


def short_runs(practice: pl.DataFrame) -> pl.DataFrame:
    """Each driver's best lap on a fresh dry set per session, relative to the field.

    Returns:
        ``session_id, event_id, driver_id, best_s, rel_best`` (fraction above the
        session's median best lap).
    """
    fresh = practice.filter(
        pl.col("compound").is_in(DRY)
        & (pl.col("tyre_age") <= FRESH_TYRE_AGE)
        & ~pl.col("is_pit_out_lap").fill_null(False)
    )
    best = fresh.group_by("session_id", "event_id", "driver_id").agg(best_s=pl.col("y").min())
    return best.with_columns(
        rel_best=pl.col("best_s") / pl.col("best_s").median().over("session_id") - 1.0
    ).sort("session_id", "driver_id")


def qualifying_gaps(quali: pl.DataFrame) -> pl.DataFrame:
    """Each driver's best qualifying lap relative to the field median of best laps.

    Returns:
        ``event_id, driver_id, rel_quali`` (fraction; null when not representative).
    """
    best = quali.group_by("event_id", "driver_id").agg(best=pl.col("y").min())
    gap = pl.col("best") / pl.col("best").median().over("event_id") - 1.0
    # A best lap more than MAX_QUALI_GAP off the field is not representative (no
    # timed lap, a crash, a red flag): the gap is unknown, not large.
    return best.with_columns(
        rel_quali=pl.when(gap <= MAX_QUALI_GAP).then(gap).otherwise(None)
    ).select("event_id", "driver_id", "rel_quali")


__all__ = [
    "DRY",
    "MIN_RUN_LAPS",
    "PRACTICE",
    "load_session_laps",
    "long_runs",
    "qualifying_gaps",
    "race_clean_laps",
    "race_fit",
    "race_targets",
    "short_runs",
    "wet_sessions",
    "with_tyre_age",
]
