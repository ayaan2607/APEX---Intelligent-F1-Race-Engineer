"""Stops and the compounds fitted, from pit records and stints."""

from __future__ import annotations

import polars as pl

from apex.models.race_data import fitted_stops


def test_compounds_come_from_the_nearest_stint_and_missing_records_from_stints() -> None:
    stints = pl.DataFrame(
        {
            "event_id": ["r1"] * 3 + ["r2"] * 2 + ["r3"] * 4,
            "driver_id": ["a"] * 9,
            "lap_start": [1, 12, 31, 1, 21, 1, 36, 37, 38],
            "compound": ["medium", "hard", "soft", "soft", "hard", "medium"] + ["hard"] * 3,
        }
    )
    stops = pl.DataFrame(
        {
            "event_id": ["r1"] * 3 + ["r3"] * 3,
            "driver_id": ["a"] * 6,
            "lap": [11, 29, 40, 35, 36, 37],
        }
    )
    out = fitted_stops(stints, stops).sort("event_id", "lap")
    assert out.rows() == [
        ("r1", "a", 11, "hard", False),
        # The stint starts a lap late in the source.
        ("r1", "a", 29, "soft", False),
        # No stint near: the compound stays unknown.
        ("r1", "a", 40, None, False),
        # A race without pit records: inferred, and flagged.
        ("r2", "a", 20, "hard", True),
        # Driving through the pit lane lap after lap is one stop.
        ("r3", "a", 35, "hard", False),
    ]
