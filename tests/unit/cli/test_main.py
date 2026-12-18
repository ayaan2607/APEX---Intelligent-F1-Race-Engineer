"""Command-line parsing."""

from __future__ import annotations

import argparse

import pytest

from apex.cli.main import USER_AGENT, _build_parser, parse_laps, parse_seasons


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
    assert race.pace_sd_scale == 0.5
    reproduce = parser.parse_args(["simulate", "evaluate", "--test-seasons", "2025"])
    assert reproduce.train_seasons == (2023, 2024)
    assert reproduce.test_seasons == (2025,)
    start = parser.parse_args(["models", "start", "train", "--no-mlflow"])
    assert start.model == "start"
    assert start.no_mlflow


def test_simulate_rejects_an_unknown_strategy_setting() -> None:
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["simulate", "race", "--event", "2025-05", "--strategies", "x"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [("15", (15,)), ("15-18", (15, 16, 17, 18)), ("20,12-13", (12, 13, 20))],
)
def test_parse_laps(text: str, expected: tuple[int, ...]) -> None:
    assert parse_laps(text) == expected


@pytest.mark.parametrize("text", ["", "x", "0", "18-15", "3-"])
def test_parse_laps_rejects_bad_input(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_laps(text)


def test_strategy_and_response_commands_parse() -> None:
    parser = _build_parser()
    windows = parser.parse_args(
        ["strategy", "windows", "--event", "2025-05", "--driver", "norris", "--laps", "15-17"]
    )
    assert windows.laps == (15, 16, 17)
    assert windows.iterations == 500
    assert not windows.no_store
    backtest = parser.parse_args(["strategy", "backtest", "--limit", "10"])
    assert backtest.train_seasons == (2023, 2024)
    assert backtest.test_seasons == (2025,)
    assert backtest.limit == 10
    assert backtest.output is None
    calibrate = parser.parse_args(["strategy", "calibrate", "--no-mlflow"])
    assert calibrate.seasons == (2023, 2024)
    assert calibrate.no_mlflow
    response = parser.parse_args(["models", "response", "evaluate"])
    assert response.model == "response"
    assert response.model_command == "evaluate"


def test_decision_commands_parse() -> None:
    parser = _build_parser()
    optimise = parser.parse_args(
        ["strategy", "optimise", "--event", "2025-05", "--driver", "norris", "--laps", "15"]
    )
    assert optimise.laps == (15,)
    assert optimise.risk_weight == 0.0
    assert not optimise.no_store
    evaluate = parser.parse_args(["strategy", "evaluate", "--forecasts-only"])
    assert evaluate.train_seasons == (2023, 2024)
    assert evaluate.test_seasons == (2025,)
    assert evaluate.forecasts_only
    team = parser.parse_args(
        ["strategy", "team", "--event", "2025-05", "--team", "mclaren", "--laps", "15-16"]
    )
    assert (team.laps, team.favour, team.driver_limit) == ((15, 16), None, 0.5)
    scored = parser.parse_args(["strategy", "team-evaluate", "--workers", "4"])
    assert (scored.test_seasons, scored.workers) == ((2025,), 4)
    timing = parser.parse_args(["strategy", "timing-evaluate"])
    assert (timing.train_seasons, timing.test_seasons) == ((2023, 2024), (2025,))
    train = parser.parse_args(["models", "stop-policy", "train", "--no-mlflow"])
    assert (train.model, train.model_command, train.no_mlflow) == ("stop-policy", "train", True)


def test_replay_and_recommend_commands_parse(capsys: pytest.CaptureFixture[str]) -> None:
    parser = _build_parser()
    run = parser.parse_args(
        ["replay", "run", "--event", "2024-05", "--driver", "norris", "--what-if", "25:hard"]
    )
    assert (run.replay, run.driver, run.team, run.speed) == ("run", "norris", None, None)
    assert run.what_if == "25:hard"
    old = parser.parse_args(["replay", "--session", "2024-01-R"])
    assert (old.replay, old.session) == (None, "2024-01-R")
    with pytest.raises(SystemExit):
        parser.parse_args(["replay", "run", "--event", "2024-05"])
    show = parser.parse_args(["recommend", "show", "--event", "2024-05", "--lap", "3"])
    assert (show.recommend, show.lap, show.run) == ("show", [3], None)
    audit = parser.parse_args(["recommend", "audit", "--event", "2024-05"])
    assert audit.recommend == "audit"
    assert "unrecognized" not in capsys.readouterr().out


def test_record_hashes_parses() -> None:
    args = _build_parser().parse_args(["models", "record-hashes"])
    assert (args.command, args.model) == ("models", "record-hashes")
