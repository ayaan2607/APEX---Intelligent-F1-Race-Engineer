"""Synthetic practice weekends with known driver pace and tyre wear.

Each weekend has an FP2 (one 10-lap long run on mediums and a soft short run per
driver), a qualifying session and a 40-lap race (mediums, then hards from a stop
that differs by driver, so fuel and wear can be told apart). Each driver's level
moves by a random weekend shock seen in every session of that weekend, so form
from earlier races is informative but not sufficient.
Lap times::

    race:     90 + level[d] + offset[c] + FUEL * lap + wear[circuit][c] * age + noise
    practice: 91 + level[d] + offset[c] + FUEL * k + wear[circuit][c] * age + noise
    quali:    88 + QUALI_SCALE * level[d] + noise

so the race-pace target, the practice long runs and qualifying all carry the
driver level, and practice wear carries the circuit's medium wear.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
import polars as pl

from apex.models.practice_data import with_tyre_age

DRIVERS = 8
CIRCUITS = ("alpha", "beta", "gamma")
FUEL = -0.05
QUALI_SCALE = 0.8
OFFSET = {"soft": -0.6, "medium": 0.0, "hard": 0.4}
RACE_LAPS = 40


def stop_lap(driver: int) -> int:
    """In-lap of ``driver_<n>``'s one stop."""
    return 14 + driver


def level(driver: int) -> float:
    """True race-pace level of ``driver_<n>`` (s; lower is faster)."""
    return -0.35 + 0.1 * driver


def wear(circuit: str, compound: str) -> float:
    """True wear (s/lap) at a circuit."""
    base = {"soft": 0.09, "medium": 0.05, "hard": 0.03}[compound]
    return base + 0.015 * CIRCUITS.index(circuit)


def race_start(season: int, race: int) -> datetime:
    """Race start of round ``race`` (1-based)."""
    return datetime(season, 3, 3, 15, tzinfo=UTC) + timedelta(days=14 * race)


def _row(
    session_type: str,
    season: int,
    race: int,
    driver: int,
    lap: int,
    y: float,
    stint: int,
    compound: str,
    stint_start: int,
    stint_end: int,
    out_lap: bool = False,
) -> dict[str, Any]:
    event_id = f"{season}-{race:02d}"
    offsets = {"FP2": timedelta(days=-2), "Q": timedelta(days=-1), "R": timedelta(0)}
    return {
        "session_id": f"{event_id}-{session_type}",
        "event_id": event_id,
        "session_type": session_type,
        "season": season,
        "round": race,
        "circuit_id": CIRCUITS[(race - 1) % len(CIRCUITS)],
        "session_start": race_start(season, race) + offsets[session_type],
        "driver_id": f"driver_{driver}",
        "team_id": f"team_{driver // 2}",
        "lap": lap,
        "y": float(y),
        "is_pit_out_lap": out_lap,
        "stint_number": stint,
        "compound": compound,
        "stint_lap_start": stint_start,
        "stint_lap_end": stint_end,
        "tyre_age_at_start": 0,
    }


def weekend_rows(
    season: int, race: int, rng: np.random.Generator, noise: float, shock: float
) -> list[dict[str, Any]]:
    """Every lap of one weekend."""
    circuit = CIRCUITS[(race - 1) % len(CIRCUITS)]
    rows = []
    for d in range(DRIVERS):
        a = level(d) + rng.normal(0, shock)
        stop = stop_lap(d)
        # FP2: soft short run (laps 1-3: out-lap, push lap, in-lap), then the long run.
        rows.append(_row("FP2", season, race, d, 1, 120.0, 1, "soft", 1, 3, out_lap=True))
        rows.append(
            _row("FP2", season, race, d, 2, 88.5 + a + rng.normal(0, noise), 1, "soft", 1, 3)
        )
        rows.append(_row("FP2", season, race, d, 3, 110.0, 1, "soft", 1, 3))
        for lap in range(4, 15):
            age = lap - 4
            y = 91 + a + FUEL * age + wear(circuit, "medium") * age + rng.normal(0, noise)
            rows.append(
                _row(
                    "FP2",
                    season,
                    race,
                    d,
                    lap,
                    120.0 if age == 0 else y,
                    2,
                    "medium",
                    4,
                    14,
                    age == 0,
                )
            )
        for lap in range(1, 4):
            y = 88 + QUALI_SCALE * a + rng.normal(0, noise) if lap == 2 else 105.0
            rows.append(_row("Q", season, race, d, lap, y, 1, "soft", 1, 3, out_lap=lap == 1))
        for lap in range(1, RACE_LAPS + 1):
            compound = "medium" if lap <= stop else "hard"
            start, end = (1, stop) if lap <= stop else (stop + 1, RACE_LAPS)
            age = lap - start
            y = (
                90
                + a
                + OFFSET[compound]
                + FUEL * lap
                + wear(circuit, compound) * age
                + rng.normal(0, noise)
            )
            if lap == 1:
                y += 5
            if lap in (stop, stop + 1):
                y += 11
            rows.append(
                _row(
                    "R",
                    season,
                    race,
                    d,
                    lap,
                    y,
                    1 if lap <= stop else 2,
                    compound,
                    start,
                    end,
                    out_lap=lap == stop + 1,
                )
            )
    return rows


def session_laps(
    seasons: Sequence[int] = (2023, 2024),
    races: int = 6,
    noise: float = 0.05,
    shock: float = 0.15,
    seed: int = 3,
) -> pl.DataFrame:
    """Laps in the shape :func:`apex.models.practice_data.load_session_laps` returns."""
    rng = np.random.default_rng(seed)
    rows = [
        r
        for s in seasons
        for race in range(1, races + 1)
        for r in weekend_rows(s, race, rng, noise, shock)
    ]
    return with_tyre_age(pl.DataFrame(rows))
