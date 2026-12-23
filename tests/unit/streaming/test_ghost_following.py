"""Asking for a followed ghost on the command line, and the switch."""

from __future__ import annotations

import pytest

from apex.core.settings import Settings
from apex.streaming.advised_run import RunRequest
from apex.streaming.ghost_following import GhostAsked


def test_a_ghost_is_written_driver_lap_plan() -> None:
    assert GhostAsked.read("leclerc@20=now:hard") == GhostAsked("leclerc", 20, "now:hard")
    assert GhostAsked.read("norris@5=25:hard,41:soft").plan == "25:hard,41:soft"
    for wrong in ("leclerc", "leclerc@=none", "@3=none", "leclerc@0=none", "leclerc@20=soon"):
        with pytest.raises(ValueError, match=r"write a ghost|lap:compound|soon"):
            GhostAsked.read(wrong)


def test_a_run_with_ghosts_must_be_stored() -> None:
    with pytest.raises(ValueError, match="stored"):
        RunRequest("2024-01", store=False, ghosts=("leclerc@20=none",))


def test_following_is_off_unless_switched_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APEX_FOLLOW_GHOSTS", raising=False)
    assert not Settings(_env_file=None).follow_ghosts
    monkeypatch.setenv("APEX_FOLLOW_GHOSTS", "true")
    assert Settings(_env_file=None).follow_ghosts
