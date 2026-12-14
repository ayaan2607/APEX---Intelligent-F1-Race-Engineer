"""Per-lap aggregates of car telemetry.

A lap runs from its recorded start for its recorded duration, ``[start, start +
lap_time)``, but never past the driver's next lap start, so laps cannot overlap
(recorded start + duration can exceed the next start by a fraction of a second).
When the duration is missing (OpenF1 often has none for lap 1 and some
pit laps) it ends where the driver's next lap starts. A lap with no start, or with
neither a duration nor a next lap, has no interval and gets no aggregate: nothing is
guessed. Samples are assigned to the lap whose interval contains them.

Aggregates are plain averages over samples, which arrive at an irregular ~3.7 Hz;
they are not weighted by time or distance. ``max_gap_s`` is the longest stretch of
the lap without a sample, including the stretches between the lap's start and its
first sample and between its last sample and its end, so a lap with a hole in its
data is visible.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

DRS_OPEN_CODES = (10, 12, 14)
"""OpenF1/FastF1 DRS codes meaning "open"; 0 and 1 are closed, 8 is "eligible"."""
FULL_THROTTLE_PCT = 99
"""Throttle at or above this is counted as full throttle."""
PEDAL_RANGE = (0, 100)
"""Throttle and brake values outside this range (e.g. OpenF1's 104 sentinel for a
stationary car) are not measurements and are left out of the aggregates."""

LAP_COLUMNS = {
    "driver_id": pl.String(),
    "lap_number": pl.Int32(),
    "start_utc": pl.Datetime("us", "UTC"),
    "lap_time_s": pl.Float64(),
}
"""Columns of the lap frame :func:`lap_aggregates` takes."""


@dataclass
class LapAggregateStats:
    """What happened to the laps offered for aggregation."""

    laps: int = 0
    aggregated: int = 0
    no_interval: int = 0
    no_samples: int = 0
    end_from_next_lap: int = 0
    unassigned_samples: int = 0


def lap_intervals(laps: pl.DataFrame) -> tuple[pl.DataFrame, LapAggregateStats]:
    """Give each lap an interval ``[lap_start, lap_end)`` where one can be derived.

    Returns:
        ``(laps with an interval: driver_id, lap_number, lap_start, lap_end, stats)``.
    """
    stats = LapAggregateStats(laps=laps.height)
    ordered = laps.sort("driver_id", "lap_number").with_columns(
        pl.col("start_utc").shift(-1).over("driver_id").alias("next_start")
    )
    with_end = ordered.with_columns(
        pl.when(pl.col("lap_time_s").is_not_null())
        .then(
            # Never past the next lap's start, so intervals cannot overlap.
            pl.min_horizontal(
                pl.col("start_utc")
                + pl.duration(microseconds=(pl.col("lap_time_s") * 1e6).round()),
                pl.col("next_start"),
            )
        )
        .otherwise(pl.col("next_start"))
        .alias("lap_end")
    )
    stats.end_from_next_lap = with_end.filter(
        pl.col("lap_time_s").is_null() & pl.col("lap_end").is_not_null()
    ).height
    valid = with_end.filter(
        pl.col("start_utc").is_not_null()
        & pl.col("lap_end").is_not_null()
        & (pl.col("lap_end") > pl.col("start_utc"))
    )
    stats.no_interval = laps.height - valid.height
    return (
        valid.select(
            "driver_id",
            "lap_number",
            pl.col("start_utc").alias("lap_start"),
            "lap_end",
        ),
        stats,
    )


def lap_aggregates(
    car: pl.DataFrame, laps: pl.DataFrame
) -> tuple[pl.DataFrame, LapAggregateStats]:
    """Aggregate car telemetry per lap.

    Args:
        car: Car-data rows with ``driver_id``, ``date``, ``speed``, ``rpm``,
            ``n_gear``, ``throttle``, ``brake``, ``drs`` (rows without a driver id
            are ignored).
        laps: Laps with :data:`LAP_COLUMNS`.

    Returns:
        ``(one row per lap with samples, stats)``. Columns match
        ``timing.lap_telemetry``.
    """
    intervals, stats = lap_intervals(laps.cast(LAP_COLUMNS))  # type: ignore[arg-type]
    pedals = {
        name: pl.when(pl.col(name).is_between(*PEDAL_RANGE)).then(pl.col(name)).alias(name)
        for name in ("throttle", "brake")
    }
    samples = (
        car.filter(pl.col("driver_id").is_not_null())
        .with_columns(*pedals.values())
        .sort("driver_id", "date")
        .join_asof(
            intervals.sort("driver_id", "lap_start"),
            left_on="date",
            right_on="lap_start",
            by="driver_id",
            strategy="backward",
            check_sortedness=False,  # both sides sorted above
        )
        .filter(pl.col("lap_end").is_not_null() & (pl.col("date") < pl.col("lap_end")))
    )
    stats.unassigned_samples = (
        car.filter(pl.col("driver_id").is_not_null()).height - samples.height
    )

    def fraction(condition: pl.Expr, column: str) -> pl.Expr:
        return pl.when(pl.col(column).is_not_null()).then(condition.cast(pl.Float64)).mean()

    gap = pl.col("date").diff().dt.total_microseconds()
    aggregates = (
        samples.group_by("driver_id", "lap_number")
        .agg(
            pl.len().alias("samples"),
            pl.max_horizontal(
                gap.max().fill_null(0),
                (pl.col("date").first() - pl.col("lap_start").first()).dt.total_microseconds(),
                (pl.col("lap_end").first() - pl.col("date").last()).dt.total_microseconds(),
            ).alias("max_gap_us"),
            pl.col("speed").min().cast(pl.Float64).alias("speed_min_kph"),
            pl.col("speed").mean().alias("speed_mean_kph"),
            pl.col("speed").max().cast(pl.Float64).alias("speed_max_kph"),
            pl.col("throttle").mean().alias("throttle_mean_pct"),
            fraction(pl.col("throttle") >= FULL_THROTTLE_PCT, "throttle").alias(
                "full_throttle_frac"
            ),
            fraction(pl.col("brake") > 0, "brake").alias("brake_frac"),
            fraction(pl.col("drs").is_in(DRS_OPEN_CODES), "drs").alias("drs_open_frac"),
            pl.col("rpm").mean().alias("rpm_mean"),
            pl.col("rpm").max().cast(pl.Float64).alias("rpm_max"),
            (pl.col("n_gear").drop_nulls().diff().drop_nulls() != 0)
            .sum()
            .cast(pl.Int32)
            .alias("gear_changes"),
        )
        .with_columns((pl.col("max_gap_us") / 1e6).alias("max_gap_s"))
        .drop("max_gap_us")
        .sort("driver_id", "lap_number")
    )
    stats.aggregated = aggregates.height
    stats.no_samples = intervals.height - aggregates.height
    return aggregates, stats


__all__ = [
    "DRS_OPEN_CODES",
    "FULL_THROTTLE_PCT",
    "LAP_COLUMNS",
    "LapAggregateStats",
    "lap_aggregates",
    "lap_intervals",
]
