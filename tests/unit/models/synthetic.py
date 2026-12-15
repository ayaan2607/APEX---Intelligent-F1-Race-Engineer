"""Synthetic lap feature rows with known fuel, compound and wear effects."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import polars as pl

FUEL = -0.05
WEAR = {"soft": 0.08, "medium": 0.05, "hard": 0.03}
OFFSET = {"soft": 0.0, "medium": 0.4, "hard": 0.8}
LEADER = "interval_to_ahead_at_line_ms:not_observable"

_COLUMNS: dict[str, pl.DataType] = {
    "session_id": pl.String(),
    "season": pl.Int64(),
    "circuit_id": pl.String(),
    "session_type": pl.String(),
    "driver_id": pl.String(),
    "lap": pl.Int64(),
    "compound": pl.String(),
    "label_compound": pl.String(),
    "stint_number": pl.Int64(),
    "tyre_age_laps": pl.Int64(),
    "stint_laps": pl.Int64(),
    "track_status": pl.String(),
    "label_track_status_worst": pl.String(),
    "label_is_pit_in_lap": pl.Boolean(),
    "label_is_pit_out_lap": pl.Boolean(),
    "track_temp_c": pl.Float64(),
    "interval_to_ahead_at_line_ms": pl.Int64(),
    "unknown": pl.List(pl.String()),
    "target_lap_time_ms": pl.Int64(),
    "last_lap_green": pl.Boolean(),
    "order_at_line": pl.Int64(),
}
SCHEMA = pl.Schema(_COLUMNS)


def race_rows(
    session_id: str,
    circuit_id: str,
    *,
    drivers: int = 4,
    race_laps: int = 40,
    noise: float = 0.0,
    seed: int = 0,
    wear: Mapping[str, float] = WEAR,
    fuel: float = FUEL,
    stints: Sequence[tuple[str, str]] = (("medium", "hard"), ("soft", "hard"), ("hard", "medium")),
) -> list[dict[str, Any]]:
    """Feature rows of one race: two stints per driver, a pit stop in between.

    Lap time = base[driver] + fuel·lap + offset[compound] + wear[compound]·age + noise,
    with age the tyre age at the start of the lap.
    """
    rng = np.random.default_rng(seed)
    season = int(session_id[:4])
    rows: list[dict[str, Any]] = []
    for d in range(drivers):
        first, second = stints[d % len(stints)]
        pit_lap = 12 + 3 * d
        base = 90.0 + 0.3 * d
        for lap in range(2, race_laps + 1):
            out_lap = lap == pit_lap + 1
            on_second = lap > pit_lap + 1
            compound = second if on_second else first
            label_compound = second if (on_second or out_lap) else first
            age = lap - (pit_lap + 1) if on_second else lap - 1
            stint_laps = age
            y = base + fuel * lap + OFFSET[label_compound] + wear[label_compound] * age
            y += float(rng.normal(0.0, noise)) if noise else 0.0
            if lap == pit_lap:
                y += 20.0
            if out_lap:
                y += 25.0
            leader = d == 0
            rows.append(
                {
                    "session_id": session_id,
                    "season": season,
                    "circuit_id": circuit_id,
                    "session_type": "R",
                    "driver_id": f"driver_{d}",
                    "lap": lap,
                    "compound": compound,
                    "label_compound": label_compound,
                    "stint_number": 2 if on_second else 1,
                    "tyre_age_laps": age,
                    "stint_laps": stint_laps,
                    "track_status": "green",
                    "label_track_status_worst": "green",
                    "label_is_pit_in_lap": lap == pit_lap,
                    "label_is_pit_out_lap": out_lap,
                    "track_temp_c": 35.0,
                    "interval_to_ahead_at_line_ms": None if leader else 5000,
                    "unknown": [LEADER] if leader else [],
                    "target_lap_time_ms": round(y * 1000),
                    "last_lap_green": True,
                    "order_at_line": d + 1,
                }
            )
    return rows


def features(
    races: int = 6,
    circuits: Sequence[str] = ("alpha", "beta", "gamma"),
    season: int = 2024,
    **kwargs: Any,
) -> pl.DataFrame:
    """Feature rows of several races at a few circuits."""
    rows: list[dict[str, Any]] = []
    for r in range(races):
        rows += race_rows(
            f"{season}-{r + 1:02d}-R", circuits[r % len(circuits)], seed=r + season, **kwargs
        )
    return pl.DataFrame(rows, schema=SCHEMA)
