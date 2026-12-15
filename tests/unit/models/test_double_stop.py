"""Double stops: pairing teammates and fitting the separation at pit exit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from apex.models.double_stop import double_stops, evaluate_separation, fit_separation

T0 = datetime(2024, 5, 5, 14, tzinfo=UTC)


def _stops(
    gaps: list[float], separation: float = 7.0, status: str = "green"
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """One double stop per race, the exit gap following the model."""
    stops, rows = [], []
    for k, gap in enumerate(gaps):
        session = f"{2023 + k % 2}-{k + 1:02d}-R"
        exits = (0.0, max(gap, separation))
        for car, exit_s in enumerate(exits):
            stops.append(
                {
                    "session_id": session,
                    "driver_id": f"d{car}",
                    "team_id": "t",
                    "lap": 20,
                    "lane_s": 23.0,
                    "exit_utc": T0 + timedelta(seconds=exit_s),
                }
            )
            rows.append(
                {
                    "session_id": session,
                    "driver_id": f"d{car}",
                    "lap": 20,
                    "season": int(session[:4]),
                    "gap_to_leader_at_line_ms": int(1000 * gap * car),
                    "label_track_status_worst": status,
                }
            )
    return pl.DataFrame(stops), pl.DataFrame(rows)


GAPS = [float(g) for g in np.linspace(0.5, 20, 24)]


def test_pairs_name_the_car_ahead_first() -> None:
    pairs = double_stops(*_stops(GAPS))
    assert pairs.height == len(GAPS)
    assert pairs["first"].unique().to_list() == ["d0"]
    assert pairs["exit_gap_s"].min() == 7.0
    assert double_stops(*_stops(GAPS, status="red")).is_empty()


def test_the_separation_is_recovered_and_beats_no_extra_loss() -> None:
    pairs = double_stops(*_stops(GAPS))
    assert fit_separation(pairs) == 7.0
    report = evaluate_separation(pairs, (2023,))
    assert report["separation_s"] == 7.0
    assert report["mae_s"] == 0.0
    assert report["mae_no_extra_loss_s"] > 0.5
    assert 0 < report["close_pairs"] < report["test_pairs"]


def test_too_few_pairs_are_refused() -> None:
    with pytest.raises(ValueError, match="too few"):
        fit_separation(double_stops(*_stops(GAPS[:4])))
