"""Training only on races before a cut-off (decision N1)."""

from __future__ import annotations

import polars as pl

from apex.models.aux_registry import AuxData
from apex.simulation.evaluation import RaceInputs, SimulationConfig
from apex.strategy.backtest import BacktestConfig, _pit_seasons

EVENTS = ["2025-24", "2026-01", "2026-02", "2026-03"]


def _frames(columns: tuple[str, ...]) -> dict[str, pl.DataFrame]:
    frame = pl.DataFrame({"event_id": EVENTS, "session_id": [f"{e}-R" for e in EVENTS]})
    return {c: frame for c in columns}


def test_inputs_before_a_race_hold_neither_it_nor_later_ones() -> None:
    names = ("grids", "results", "strategies", "lap1", "session_laps", "deployments")
    cut = RaceInputs(**_frames(names)).before("2026-02")
    for name in names:
        assert getattr(cut, name)["event_id"].to_list() == ["2025-24", "2026-01"], name


def test_supporting_data_before_a_race_hold_neither_it_nor_later_ones() -> None:
    names = ("stops", "hazard", "pace_laps", "features", "weather_rows")
    frame = _frames(("x",))["x"]
    cut = AuxData(frame, {}, frame, frame, frame, frame, {}).before("2026-02")
    for name in names:
        assert getattr(cut, name)["event_id"].to_list() == ["2025-24", "2026-01"], name


def test_settings_without_a_cut_off_describe_themselves_as_before() -> None:
    assert not {"until", "events"} & set(SimulationConfig().to_dict())
    assert not {"until", "events"} & set(BacktestConfig().to_dict())
    limited = SimulationConfig(until="2026-05", events=("2026-05",)).to_dict()
    assert (limited["until"], limited["events"]) == ("2026-05", ["2026-05"])


def test_a_tested_season_gives_pit_losses_only_behind_a_cut_off() -> None:
    old = BacktestConfig(train_seasons=(2023, 2024, 2025), test_seasons=(2026,))
    assert _pit_seasons(old) == tuple(range(2018, 2026))
    adapted = BacktestConfig(
        train_seasons=(2023, 2024, 2025, 2026), test_seasons=(2026,), until="2026-05"
    )
    assert _pit_seasons(adapted) == tuple(range(2018, 2027))
    assert _pit_seasons(BacktestConfig((2024,), (2023,))) == (2018, 2019, 2020, 2021, 2022, 2024)
