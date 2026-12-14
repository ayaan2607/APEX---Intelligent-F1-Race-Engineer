"""Command-line parsing."""

from __future__ import annotations

import argparse

import pytest

from apex.cli.main import USER_AGENT, parse_seasons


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
