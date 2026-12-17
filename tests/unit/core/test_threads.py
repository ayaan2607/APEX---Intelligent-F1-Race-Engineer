"""The thread limit reaches new processes and respects what was set."""

from __future__ import annotations

import os

import pytest

from apex.core.threads import one_thread_per_library


def test_the_limit_is_set_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    one_thread_per_library()
    assert os.environ["OMP_NUM_THREADS"] == "1"
    monkeypatch.setenv("OMP_NUM_THREADS", "3")
    one_thread_per_library()
    assert os.environ["OMP_NUM_THREADS"] == "3"
