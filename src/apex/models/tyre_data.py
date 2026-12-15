"""Training and evaluation data for the tyre model (M01), from the lap feature set.

The tyre model is judged on a forecasting task that can be checked against real
laps without leakage: after the first ``anchor_laps`` clean laps of a stint, predict
the lap times of the stint's later clean laps. Everything a forecast uses is known
when the last anchor lap ends: the anchor laps' times, the future laps' lap numbers
and tyre ages (deterministic), and the conditions of the last anchor lap (track
temperature and traffic are held at those values; their future values are not).

Only dry races are used: sessions where at least ``WET_SESSION_SHARE`` of laps were
run on intermediates or wets are left out, as are wet-tyre laps elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

from apex.features.store import clean_lap_filter

DRY_COMPOUNDS = ("soft", "medium", "hard")
WET_COMPOUNDS = ("intermediate", "wet")
WET_SESSION_SHARE = 0.05
TRAFFIC_BINS_MS = (1000, 2000, 3000)
LEADER_REASON = "interval_to_ahead_at_line_ms:not_observable"

# Columns of a prepared lap frame.
LAP_COLUMNS = (
    "session_id",
    "season",
    "circuit_id",
    "driver_id",
    "group",
    "stint",
    "lap",
    "compound",
    "age",
    "stint_lap",
    "track_temp_c",
    "traffic_1s",
    "traffic_2s",
    "traffic_3s",
    "y",
)
# Conditions held at the last anchor lap's value when forecasting.
PERSISTED = ("track_temp_c", "traffic_1s", "traffic_2s", "traffic_3s")


@dataclass(frozen=True, slots=True)
class PreparedLaps:
    """Clean dry race laps ready for the tyre model, and what was left out."""

    laps: pl.DataFrame
    excluded: dict[str, int] = field(default_factory=dict)


def prepare_laps(features: pl.LazyFrame) -> PreparedLaps:
    """Select and shape the laps the tyre model learns from.

    Args:
        features: The lap feature set (any seasons).

    Returns:
        One row per clean dry race lap, sorted by session, driver and lap.
        ``stint_lap`` is the number of laps already completed in the stint (the
        out-lap counts, so the first flying lap has 1). Traffic
        flags say whether the car ahead was within 1, 1-2 or 2-3 s at the line;
        a leader has no car ahead (all flags false). Rows whose traffic or track
        temperature is unknown for another reason are left out and counted.
    """
    races = features.filter(pl.col("session_type") == "R").collect()
    wet_share = races.group_by("session_id").agg(
        share=pl.col("compound").is_in(WET_COMPOUNDS).fill_null(False).mean()
    )
    wet_sessions = wet_share.filter(pl.col("share") >= WET_SESSION_SHARE)["session_id"].to_list()
    excluded: dict[str, int] = {"wet_session_laps": 0, "not_clean": 0, "wet_compound": 0}
    excluded["wet_session_laps"] = races.filter(pl.col("session_id").is_in(wet_sessions)).height
    dry = races.filter(~pl.col("session_id").is_in(wet_sessions))
    clean = dry.filter(clean_lap_filter().fill_null(False))
    excluded["not_clean"] = dry.height - clean.height
    on_dry = clean.filter(pl.col("compound").is_in(DRY_COMPOUNDS))
    excluded["wet_compound"] = clean.height - on_dry.height

    gap = pl.col("interval_to_ahead_at_line_ms")
    leader = pl.col("unknown").list.contains(LEADER_REASON)
    shaped = on_dry.with_columns(
        group=pl.concat_str("session_id", "driver_id", separator="/"),
        stint=pl.concat_str(
            "session_id", "driver_id", pl.col("stint_number").cast(pl.String), separator="/"
        ),
        age=pl.col("tyre_age_laps").cast(pl.Float64),
        stint_lap=pl.col("stint_laps").cast(pl.Int64),
        y=pl.col("target_lap_time_ms") / 1000.0,
        traffic_1s=pl.when(leader).then(False).otherwise(gap < TRAFFIC_BINS_MS[0]),
        traffic_2s=pl.when(leader)
        .then(False)
        .otherwise((gap >= TRAFFIC_BINS_MS[0]) & (gap < TRAFFIC_BINS_MS[1])),
        traffic_3s=pl.when(leader)
        .then(False)
        .otherwise((gap >= TRAFFIC_BINS_MS[1]) & (gap < TRAFFIC_BINS_MS[2])),
    )
    known = shaped.filter(
        pl.col("traffic_1s").is_not_null()
        & pl.col("track_temp_c").is_not_null()
        & pl.col("age").is_not_null()
        & pl.col("stint_lap").is_not_null()
        & pl.col("stint_number").is_not_null()
    )
    excluded["unknown_condition"] = shaped.height - known.height
    laps = known.select(
        pl.col("session_id"),
        pl.col("season").cast(pl.Int64),
        pl.col("circuit_id"),
        pl.col("driver_id"),
        pl.col("group"),
        pl.col("stint"),
        pl.col("lap").cast(pl.Int64),
        pl.col("compound"),
        pl.col("age"),
        pl.col("stint_lap"),
        pl.col("track_temp_c").cast(pl.Float64),
        pl.col("traffic_1s"),
        pl.col("traffic_2s"),
        pl.col("traffic_3s"),
        pl.col("y"),
    ).sort("session_id", "driver_id", "lap")
    return PreparedLaps(laps=laps, excluded=excluded)


@dataclass(frozen=True, slots=True)
class ForecastTask:
    """Anchor laps and the later laps to forecast, per stint.

    Attributes:
        anchors: The first ``anchor_laps`` clean laps of each usable stint.
        targets: The stint's later clean laps, with ``horizon`` (laps after the last
            anchor lap) and the persisted conditions of the last anchor lap; their
            own conditions are replaced, so nothing observed after the forecast
            origin can reach a forecast.
    """

    anchors: pl.DataFrame
    targets: pl.DataFrame


def forecast_task(laps: pl.DataFrame, anchor_laps: int = 3) -> ForecastTask:
    """Split each stint into anchor laps and laps to forecast.

    Args:
        laps: Prepared laps (:func:`prepare_laps`).
        anchor_laps: Clean laps observed before the forecast origin.

    Returns:
        The task; stints with no clean lap after the anchors are not used.
    """
    if anchor_laps < 1:
        raise ValueError("anchor_laps must be at least 1")
    ranked = laps.sort("stint", "lap").with_columns(
        rank=pl.int_range(pl.len()).over("stint"), count=pl.len().over("stint")
    )
    usable = ranked.filter(pl.col("count") > anchor_laps)
    anchors = usable.filter(pl.col("rank") < anchor_laps).drop("rank", "count")
    origin = anchors.group_by("stint").agg(
        pl.col("lap").max().alias("origin_lap"),
        *(pl.col(c).sort_by("lap").last().alias(f"origin_{c}") for c in PERSISTED),
    )
    targets = (
        usable.filter(pl.col("rank") >= anchor_laps)
        .drop("rank", "count", *PERSISTED)
        .join(origin, on="stint", how="inner")
        .with_columns(
            horizon=pl.col("lap") - pl.col("origin_lap"),
            **{c: pl.col(f"origin_{c}") for c in PERSISTED},
        )
        .drop(*(f"origin_{c}" for c in PERSISTED))
        .select(*LAP_COLUMNS, "origin_lap", "horizon")
        .sort("stint", "lap")
    )
    return ForecastTask(anchors=anchors.select(LAP_COLUMNS), targets=targets)


__all__ = [
    "DRY_COMPOUNDS",
    "LAP_COLUMNS",
    "PERSISTED",
    "WET_SESSION_SHARE",
    "ForecastTask",
    "PreparedLaps",
    "forecast_task",
    "prepare_laps",
]
