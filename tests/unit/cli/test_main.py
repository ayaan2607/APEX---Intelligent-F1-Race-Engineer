"""Command-line parsing."""

from __future__ import annotations

import argparse

import pytest

from apex.cli.main import USER_AGENT, _build_parser, parse_seasons


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2024", (2024,)),
        ("2018-2020", (2018, 2019, 2020)),
        ("2021,2019-2020,2021", (2019, 2020, 2021)),
    ],
)
def test_parse_seasons(text: str, expected: tuple[int, ...]) -> None:
    assert parse_seasons(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "2020-2018", "1900", "2024-"])
def test_parse_seasons_rejects_bad_input(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_seasons(text)


def test_user_agent_identifies_the_client_without_personal_data() -> None:
    assert USER_AGENT.startswith("APEX-F1-Research/")
    assert "@" not in USER_AGENT


def test_simulate_commands_parse() -> None:
    parser = _build_parser()
    race = parser.parse_args(["simulate", "race", "--event", "2025-05", "--strategies", "actual"])
    assert race.strategies == "actual"
    assert race.iterations == 2000
    assert race.seed == 7
    assert not race.deterministic
    assert race.pace_sd_scale == 0.25
    reproduce = parser.parse_args(["simulate", "evaluate", "--test-seasons", "2025"])
    assert reproduce.train_seasons == (2023, 2024)
    assert reproduce.test_seasons == (2025,)
    start = parser.parse_args(["models", "start", "train", "--no-mlflow"])
    assert start.model == "start"
    assert start.no_mlflow


def test_simulate_rejects_an_unknown_strategy_setting() -> None:
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["simulate", "race", "--event", "2025-05", "--strategies", "x"])
