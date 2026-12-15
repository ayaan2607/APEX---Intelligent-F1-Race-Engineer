"""Start model: kinds, fitting, serialisation and metrics on synthetic starts."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.start import StartModel, evaluate_start, rps, start_metrics, start_table


def table(races: int = 12, cars: int = 12, seed: int = 0) -> pl.DataFrame:
    """Lap-1 positions: grid order plus noise growing down the grid; one DNF a race."""
    rng = np.random.default_rng(seed)
    rows = []
    for r in range(races):
        grid = np.arange(1, cars + 1)
        score = grid + rng.standard_normal(cars) * (0.5 + 0.15 * grid)
        lap1 = (np.argsort(np.argsort(score)) + 1).astype(float)
        lap1[rng.integers(cars)] = np.nan
        for g, p in zip(grid, lap1, strict=True):
            rows.append(
                {
                    "event_id": f"2024-{r + 1:02d}",
                    "driver_id": f"d{g}",
                    "grid": int(g),
                    "lap1_position": None if np.isnan(p) else int(p),
                    "form_rank": float(g),
                }
            )
    return pl.DataFrame(rows)


def test_grid_kind_keeps_the_grid() -> None:
    model = StartModel("grid")
    grid = np.array([3.0, 1.0, 2.0])
    positions = model.positions(grid, grid, np.random.default_rng(0), 5)
    assert (positions == np.array([3, 1, 2])).all()


def test_latent_spread_grows_down_the_grid() -> None:
    model = StartModel("latent", spread=1.0, slope=2.0)
    sd = model.sd(np.array([1.0, 20.0]), 20)
    assert sd[0] == pytest.approx(1.0)
    assert sd[1] == pytest.approx(3.0)


def test_fit_learns_retirement_rate_and_beats_the_grid() -> None:
    data = table()
    latent = StartModel("latent")
    latent.fit(data)
    assert latent.retire_lap1 == pytest.approx(1 / 12)
    grid = StartModel("grid")
    grid.fit(data)
    assert start_metrics(latent, data)["rps"] < start_metrics(grid, data)["rps"]


def test_round_trip() -> None:
    model = StartModel("bucket")
    model.fit(table())
    again = StartModel.from_dict(model.to_dict())
    assert again.to_dict() == model.to_dict()


def test_rps_zero_for_a_certain_correct_forecast() -> None:
    actual = np.array([1, 2, 3])
    assert rps(np.tile(actual, (10, 1)), actual) == pytest.approx(0.0)
    assert rps(np.tile(actual[::-1], (10, 1)), actual) > 0.1


def test_evaluate_chooses_a_probabilistic_kind() -> None:
    data = table(races=10)
    events = sorted(data["event_id"].unique().to_list())
    report = evaluate_start(data, events[:8], events[8:], folds=2)
    assert report["chosen"] in {"bucket", "latent"}
    assert set(report["forward"]) == {"grid", "bucket", "latent"}


def test_start_table_ranks_form_and_falls_back_to_grid() -> None:
    grids = pl.DataFrame(
        {
            "event_id": ["e"] * 3,
            "driver_id": ["a", "b", "c"],
            "grid": [1, 2, 3],
            "pole_s": [80.0] * 3,
        }
    )
    lap1 = pl.DataFrame(
        {
            "event_id": ["e"] * 2,
            "driver_id": ["a", "b"],
            "lap1_position": [2, 1],
            "lap1_gap_s": [1.0, 0.0],
        }
    )
    form = pl.DataFrame({"event_id": ["e"] * 2, "driver_id": ["a", "b"], "form": [0.3, -0.2]})
    out = start_table(grids, lap1, form)
    assert out["form_rank"].to_list() == [2.0, 1.0, 3.0]
    assert out["lap1_position"].to_list() == [2, 1, None]


def test_model_report_reads_start_metrics() -> None:
    from datetime import UTC, datetime

    from apex.models.registry import format_model_versions

    base = {
        "model_name": "start",
        "created_at": datetime(2026, 12, 15, tzinfo=UTC),
        "training_rows": 10,
        "spec": {"kind": "latent"},
    }
    old = {**base, "version": 1, "metrics": {"cv": {"rps": 0.06}, "forward": {"rps": 0.05}}}
    new = {
        **base,
        "version": 2,
        "metrics": {"headline": {"metric": "lap-1 RPS", "cv": 0.061, "test": 0.048}},
    }
    table = format_model_versions([old, new])
    assert "0.06 " in table
    assert "0.048" in table
