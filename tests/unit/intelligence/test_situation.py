"""Traffic and battle rules on synthetic gaps."""

from __future__ import annotations

import polars as pl

from apex.intelligence.situation import situations_at


def _rows(gaps: dict[str, list[float | None]], green: bool = True, first: int = 8) -> pl.DataFrame:
    """Rows for laps ``first``...; cars keep the order of ``gaps``."""
    return pl.DataFrame(
        [
            {
                "driver_id": driver,
                "lap": first + k,
                "order_at_line": place,
                "interval_to_ahead_at_line_ms": None if gap is None else int(gap * 1000),
                "last_lap_green": green,
                "track_status": "green",
            }
            for place, (driver, values) in enumerate(gaps.items(), start=1)
            for k, gap in enumerate(values)
        ],
        schema_overrides={"interval_to_ahead_at_line_ms": pl.Int64},
    )


def test_air_battle_and_train() -> None:
    rows = _rows({"a": [None] * 3, "b": [0.9, 0.5, 0.7], "c": [1.4, 1.6, 1.2], "d": [9.0, 8, 7]})
    found = situations_at(rows, 9)
    assert found["a"].air == "clean air"
    assert found["a"].defending == "b"
    assert (found["b"].air, found["b"].attacking, found["b"].gap_ahead_s) == (
        "following",
        "a",
        0.7,
    )
    assert (found["c"].air, found["c"].attacking) == ("dirty air", None)
    assert found["d"].air == "clean air"
    assert [found[d].train for d in "abcd"] == [3, 3, 3, 1]


def test_one_lap_out_of_range_is_not_a_battle() -> None:
    rows = _rows({"a": [None] * 3, "b": [0.5, 1.3, 0.6]})
    found = situations_at(rows, 9)
    assert found["b"].air == "following"
    assert found["b"].attacking is None
    assert found["a"].defending is None


def test_a_new_car_ahead_is_not_a_battle() -> None:
    rows = _rows({"a": [None] * 3, "b": [0.5] * 3, "c": [0.5] * 3})
    swap = {"a": 2, "b": 1}
    rows = rows.with_columns(
        order_at_line=pl.when((pl.col("lap") == 8) & pl.col("driver_id").is_in(["a", "b"]))
        .then(pl.col("driver_id").replace_strict(swap, default=None))
        .otherwise(pl.col("order_at_line"))
    )
    assert situations_at(rows, 9)["c"].attacking is None


def test_nothing_is_said_after_a_safety_car_or_too_early() -> None:
    gaps: dict[str, list[float | None]] = {"a": [None] * 3, "b": [0.5] * 3}
    assert situations_at(_rows(gaps, green=False), 9)["b"].air is None
    early = situations_at(_rows({k: v[:2] for k, v in gaps.items()}), 8)["b"]
    assert early.air is None
    assert early.reason is not None


def test_later_rows_change_nothing() -> None:
    rows = _rows({"a": [None] * 5, "b": [0.5, 0.5, 0.5, 4.0, 4.0]})
    assert situations_at(rows, 9) == situations_at(rows.filter(pl.col("lap") <= 10), 9)
