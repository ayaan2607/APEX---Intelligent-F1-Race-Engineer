"""Loss of a neutralised stop against cars at the same moment (Milestone 24, decision N9).

:func:`apex.models.pit_loss.stop_losses` compares a stop with the field's median on the same
lap number. Under a safety car, cars far apart drive one lap number at different moments, so a
car far behind is compared with cars that were still racing. Here the two laps of a stop are
compared with the two laps of the cars that started a lap at about the same time.

Not used by any model: it did not pass the test on races with a known loss
(:mod:`apex.models.stop_truth`, ``docs/models/stop-measurement.md``).
"""

from __future__ import annotations

import polars as pl

from apex.models.aux_data import neutralised_laps

CAR = ("session_id", "driver_id")
MIN_CARS = 2
MIN_PACE_LAPS = 5
WINDOWS = (10.0, 20.0, 30.0)


def lap_clock(laps: pl.DataFrame) -> pl.DataFrame:
    """``laps`` with ``start``: seconds from the race start to the start of each lap.

    Lap times (``session_id, driver_id, lap, y``) are summed from lap 1; after a missing lap
    the start is unknown (null).
    """
    ordered = laps.sort(*CAR, "lap")
    gapless = (pl.col("lap") == pl.col("lap").cum_count().over(CAR)) & (
        pl.col("y").is_null().cum_sum().over(CAR) == 0
    )
    time = pl.col("y").fill_null(0.0)
    return ordered.with_columns(start=pl.when(gapless).then(time.cum_sum().over(CAR) - time))


def moment_losses(
    laps: pl.DataFrame,
    pits: pl.DataFrame,
    stops: pl.DataFrame,
    window_s: float,
    correct_pace: bool,
) -> pl.DataFrame:
    """Loss of each stop against cars that started a lap within ``window_s`` of it.

    Args:
        laps: Output of :func:`lap_clock`.
        pits: Every pit stop (``session_id, driver_id, lap``).
        stops: The stops to measure (``session_id, driver_id, lap``).
        window_s: Largest difference between the two lap starts.
        correct_pace: Take out the two cars' difference in green pace.

    Returns:
        ``session_id, driver_id, lap, loss, cars``; stops with fewer than :data:`MIN_CARS`
        such cars are missing.
    """
    if window_s <= 0:
        raise ValueError("window_s must be positive")
    near = (
        pl.concat([pits.select(*CAR, pl.col("lap") + d) for d in (-1, 0, 1)])
        .unique()
        .with_columns(stopping=pl.lit(True))
    )
    table = laps.select(*CAR, "lap", "y", "start").join(near, on=[*CAR, "lap"], how="left")
    following = laps.select(*CAR, pl.col("lap") - 1, y_next="y")
    table = table.join(following, on=[*CAR, "lap"], how="left").with_columns(
        two=pl.col("y") + pl.col("y_next")
    )
    field = neutralised_laps(laps)
    pace = (
        table.filter(pl.col("stopping").is_null() & (pl.col("lap") > 1))
        .join(field.filter(~pl.col("neutral")), on=["session_id", "lap"])
        .with_columns(rel=pl.col("y") - pl.col("field_median"))
        .drop_nulls("rel")
        .group_by(CAR)
        .agg(pace=pl.col("rel").median(), pace_laps=pl.len())
        .filter(pl.col("pace_laps") >= MIN_PACE_LAPS)
        .drop("pace_laps")
    )
    table = table.join(pace, on=list(CAR), how="left").drop_nulls(["start", "two"])
    if correct_pace:
        table = table.drop_nulls("pace")
    own = stops.select(*CAR, "lap").join(
        table.select(*CAR, "lap", "start", "two", "pace"), on=[*CAR, "lap"]
    )
    others = table.filter(pl.col("stopping").is_null() & (pl.col("lap") > 1)).select(
        "session_id",
        other="driver_id",
        other_start="start",
        other_two="two",
        other_pace="pace",
    )
    pairs = own.join(others, on="session_id").filter(
        (pl.col("other") != pl.col("driver_id"))
        & ((pl.col("other_start") - pl.col("start")).abs() <= window_s)
    )
    difference = pl.col("two") - pl.col("other_two")
    if correct_pace:
        difference = difference - 2.0 * (pl.col("pace") - pl.col("other_pace"))
    return (
        pairs.with_columns(difference=difference)
        .group_by(*CAR, "lap")
        .agg(loss=pl.col("difference").median(), cars=pl.len())
        .filter(pl.col("cars") >= MIN_CARS)
        .sort(*CAR, "lap")
    )


__all__ = ["MIN_CARS", "WINDOWS", "lap_clock", "moment_losses"]
