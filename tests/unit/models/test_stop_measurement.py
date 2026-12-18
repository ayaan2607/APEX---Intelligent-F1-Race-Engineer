"""Stop losses against cars at the same moment, and races with a known loss."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.pit_loss import stop_losses
from apex.models.stop_moment import lap_clock, moment_losses
from apex.models.stop_truth import (
    PRESENT,
    choose_variant,
    errors,
    known_races,
    measured,
    variant,
)


def _laps(times: dict[str, list[float | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"session_id": "s", "driver_id": d, "lap": n, "y": y}
            for d, ys in times.items()
            for n, y in enumerate(ys, start=1)
        ],
        schema_overrides={"lap": pl.Int64, "y": pl.Float64},
    )


def test_the_clock_sums_laps_and_stops_at_a_missing_one() -> None:
    clock = lap_clock(_laps({"a": [10.0, 11.0, None, 12.0]}))
    assert clock["start"].to_list() == [0.0, 10.0, None, None]


def test_a_car_a_lap_down_is_compared_with_cars_at_the_same_moment() -> None:
    """The track slows at 1000 s for all; the stopping car is then one lap behind."""

    def times(lap_s: float) -> list[float | None]:
        out: list[float | None] = []
        clock = 0.0
        for _ in range(18):
            y = lap_s if clock < 1000.0 else 1.4 * lap_s
            out.append(y)
            clock += y
        return out

    fast: dict[str, list[float | None]] = {f"f{i}": times(90.0) for i in range(8)}
    slow = {f"s{i}": times(100.0) for i in range(4)}
    slow["s0"][10] = 140.0 + 8.0
    slow["s0"][11] = 140.0 + 7.0
    laps = _laps({**fast, **slow})
    pits = pl.DataFrame({"session_id": ["s"], "driver_id": ["s0"], "lap": [11]})
    found = moment_losses(lap_clock(laps), pits, pits, 5.0, correct_pace=False)
    assert found.row(0, named=True)["loss"] == pytest.approx(15.0)
    assert found.row(0, named=True)["cars"] == 3
    with pytest.raises(ValueError, match="positive"):
        moment_losses(lap_clock(laps), pits, pits, 0.0, correct_pace=False)


def test_generated_races_are_consistent_and_reproducible() -> None:
    laps, pits, truth = known_races(4, seed=3)
    again = known_races(4, seed=3)
    assert laps.equals(again[0])
    assert truth.equals(again[2])
    assert pits.height == truth.height
    green = truth.filter(pl.col("clear") & (pl.col("kind") == "green"))
    assert green["truth"].median() == pytest.approx(22.0, abs=5.0)
    # On green stops, where both moments agree, the present method finds the true loss.
    stops, _ = stop_losses(laps, pits)
    both = green.join(
        stops.filter(pl.col("condition") == "green"), on=["session_id", "driver_id", "lap"]
    )
    error = (both["loss"] - both["truth"]).to_numpy()
    assert abs(float(np.median(error))) < 1.5


def test_the_rule_takes_the_widest_window_nearly_as_good() -> None:
    base = {"stops": 9.0, "measured": 9.0, "mae_measured": 1.0}
    found = {
        variant(w, p): {**base, "mae": 9.0, "bias": 9.0}
        for w in (10, 20, 30)
        for p in (False, True)
    }
    found[PRESENT] = {**base, "mae": 5.0, "bias": -2.0}
    assert choose_variant(found) is None
    found["w10"] |= {"mae": 2.0, "bias": 0.5}
    found["w20"] |= {"mae": 2.09, "bias": -0.5}
    found["w30"] |= {"mae": 2.2, "bias": 0.1}
    assert choose_variant(found) == (20.0, False)


def test_errors_use_the_stops_every_method_measures() -> None:
    laps, pits, truth = known_races(3, seed=5)
    table = measured(laps, pits, truth)
    found = errors(table)
    assert len({row["stops"] for row in found.values()}) == 1
    assert found["w30"]["measured"] >= found["w10"]["measured"]
