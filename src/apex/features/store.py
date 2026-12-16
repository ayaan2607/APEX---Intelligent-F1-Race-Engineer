"""Read stored feature sets, and the standard lap filters used for analysis.

The files are written by :mod:`apex.streaming.features`; this module only reads
them, so research code (notebooks, model training) needs no database access.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import polars as pl

from apex.features import laps

_DTYPES: dict[str, Any] = {
    "Int64": pl.Int64,
    "Float64": pl.Float64,
    "String": pl.String,
    "Boolean": pl.Boolean,
    "Datetime": pl.Datetime("us", "UTC"),
    "List(String)": pl.List(pl.String),
}
SCHEMA = pl.Schema({c.name: _DTYPES[c.dtype] for c in laps.COLUMNS})


def to_frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    """Rows as a frame with the declared column types, sorted by driver and lap."""
    frame = pl.DataFrame(rows, schema=SCHEMA, orient="row") if rows else SCHEMA.to_frame()
    return frame.sort("driver_id", "lap")


def lap_feature_files(processed_root: Path, seasons: Iterable[int] | None = None) -> list[Path]:
    """Files of the current lap feature-set version, sorted by path.

    Args:
        processed_root: Root of processed datasets.
        seasons: Only these seasons (``None`` = all built).

    Returns:
        Parquet paths.
    """
    base = processed_root / "features" / laps.FEATURE_SET / f"v{laps.VERSION}"
    wanted = None if seasons is None else {f"season={s}" for s in seasons}
    return sorted(
        path
        for path in base.glob("season=*/session_id=*/data.parquet")
        if wanted is None or path.parent.parent.name in wanted
    )


def scan_lap_features(processed_root: Path, seasons: Iterable[int] | None = None) -> pl.LazyFrame:
    """Lazily scan the lap feature set.

    Args:
        processed_root: Root of processed datasets.
        seasons: Only these seasons (``None`` = all built).

    Returns:
        A lazy frame with the declared columns (season and session are columns of
        the files, not inferred from paths).

    Raises:
        FileNotFoundError: If no file has been built.
    """
    files = lap_feature_files(processed_root, seasons)
    if not files:
        raise FileNotFoundError(
            f"no {laps.FEATURE_SET} v{laps.VERSION} files under {processed_root}; "
            "run `apex features build` first"
        )
    return pl.scan_parquet(files, hive_partitioning=False)


def clean_lap_filter() -> pl.Expr:
    """Laps fit for pace and tyre analysis.

    A clean lap has a lap time, was run entirely under green (both at its start and
    at its worst moment), is neither a pit in- nor out-lap (if either is unknown the
    lap is not clean), and starts on a known compound. Rain, traffic and
    outliers are not filtered here: they are effects to study, not noise to hide.
    """
    return (
        pl.col("target_lap_time_ms").is_not_null()
        & (pl.col("track_status") == "green")
        & (pl.col("label_track_status_worst") == "green")
        & pl.col("label_is_pit_in_lap").eq_missing(False)  # null is not clean
        & pl.col("label_is_pit_out_lap").eq_missing(False)
        & pl.col("compound").is_not_null()
        & (pl.col("compound") == pl.col("label_compound"))
    )


__all__ = ["clean_lap_filter", "lap_feature_files", "scan_lap_features"]
