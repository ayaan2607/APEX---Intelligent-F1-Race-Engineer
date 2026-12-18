"""Stint limits learned from the stints teams really drive (Milestone 25).

The optimiser may not plan longer stints than its limits, because the tyre curve has no
cliff. :func:`learned_limits` sets them from recent dry races before the one being advised.
The rules, and whether the learned limits are used, are in ``docs/models/stint-limits.md``.
"""

from __future__ import annotations

import polars as pl

from apex.models.practice_data import wet_sessions
from apex.strategy.optimiser import COMPOUNDS, PRESENT_LIMITS, Limits

MIN_LAPS = 5
"""Shorter stints are repairs, penalties or the last laps, not a choice of length."""
RECENT_RACES = 24
MIN_STINTS = 30
"""With fewer stints of a compound its present limit stays."""


def race_stints(features: pl.DataFrame, special: frozenset[str] = frozenset()) -> pl.DataFrame:
    """``event_id, driver_id, compound, age``: tyre age at the end of each dry-race stint.

    Args:
        features: Lap features; only races are used.
        special: Races with their own stint rule, left out.
    """
    races = features.filter(pl.col("session_type") == "R")
    skipped = [*wet_sessions(races), *(f"{e}-R" for e in special)]
    return (
        races.filter(~pl.col("session_id").is_in(skipped))
        .filter(pl.col("label_stint_number").is_not_null())
        .group_by("session_id", "driver_id", "label_stint_number")
        .agg(
            compound=pl.col("label_compound").drop_nulls().mode().sort().first(),
            age=pl.col("label_tyre_age_laps").max(),
            laps=pl.len(),
        )
        .filter((pl.col("laps") >= MIN_LAPS) & pl.col("age").is_not_null())
        .filter(pl.col("compound").is_in(COMPOUNDS))
        .select(
            pl.col("session_id").str.slice(0, 7).alias("event_id"), "driver_id", "compound", "age"
        )
        .sort("event_id", "driver_id", "age")
    )


def learned_limits(
    stints: pl.DataFrame, quantile: float, before: str | None = None, races: int = RECENT_RACES
) -> Limits:
    """The ``quantile`` of stint lengths per compound in the latest ``races`` races.

    Args:
        stints: From :func:`race_stints`.
        quantile: Share of real stints that the limit allows.
        before: Only races before this one (``None``: all of ``stints``).
        races: How many races to look back.
    """
    if not 0 < quantile < 1:
        raise ValueError("the quantile must lie between 0 and 1")
    known = stints if before is None else stints.filter(pl.col("event_id") < before)
    recent = known["event_id"].unique().sort().tail(races)
    known = known.filter(pl.col("event_id").is_in(recent.to_list()))
    out = []
    for compound, present in zip(COMPOUNDS, PRESENT_LIMITS, strict=True):
        ages = known.filter(pl.col("compound") == compound)["age"]
        limit = ages.quantile(quantile, "linear") if ages.len() >= MIN_STINTS else None
        out.append(present if limit is None else round(limit))
    return out[0], out[1], out[2]


__all__ = ["MIN_LAPS", "MIN_STINTS", "RECENT_RACES", "learned_limits", "race_stints"]
