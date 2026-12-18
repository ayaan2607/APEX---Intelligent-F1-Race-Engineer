"""The ``season`` commands' arguments."""

from __future__ import annotations

import pytest

from apex.cli import season_commands
from apex.cli.main import _build_parser


def test_races_run_from_the_first_to_the_last() -> None:
    args = _build_parser().parse_args(
        ["season", "models", "--season", "2026", "--first", "9", "--last", "11"]
    )
    assert season_commands._events(args) == ("2026-09", "2026-10", "2026-11")


@pytest.mark.parametrize("command", ["models", "strategy", "drift"])
def test_the_last_race_must_be_stated(command: str) -> None:
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["season", command, "--season", "2026"])


def test_ways_name_a_model_and_a_way() -> None:
    base = ["season", "models", "--season", "2026", "--last", "11", "--ways"]
    args = _build_parser().parse_args([*base, "start=weighted_10", "tyre=old"])
    assert args.ways == [("start", "weighted_10"), ("tyre", "old")]
    with pytest.raises(SystemExit):
        _build_parser().parse_args([*base, "start=best"])
