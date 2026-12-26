"""Runs in processes of their own: one at a time, controllable, never left behind."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from typing import Any
from uuid import UUID, uuid4

import pytest

from apex.core.settings import Settings
from apex.streaming.advised_run import INTERRUPTED, STOPPED, RunRequest, StopRun
from apex.streaming.run_process import BusyError, NotRunningError, RunKeeper, _Orders

REQUEST = RunRequest("2024-01")


class _FakeRun:
    def obey(self, do: str, value: Any) -> None:
        if do == "stop":
            raise StopRun
        if do == "lap":
            raise ValueError(f"the race has no lap {value}")


def obedient(pipe: Any, _settings: Any, _kind: str, _request: Any, _run_id: UUID) -> None:
    """Carries out orders until told to stop or left alone."""
    orders, run = _Orders(pipe), _FakeRun()
    orders.tell({"ready": True})
    try:
        while True:
            orders.carry_out(run)  # type: ignore[arg-type]
            time.sleep(0.01)
    except StopRun:
        return


def failing(pipe: Any, *_: Any) -> None:
    """Reports why it fails."""
    pipe.send({"failed": "LookupError: no such race"})


def dying(*_: Any) -> None:
    """Dies without a word."""
    raise SystemExit(3)


def until(true: Callable[[], bool]) -> None:
    end = time.monotonic() + 60
    while not true():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


@pytest.fixture
def keeper() -> Iterator[RunKeeper]:
    found = RunKeeper(Settings(), obedient)
    yield found
    found.close()


def test_one_run_at_a_time_and_it_obeys(keeper: RunKeeper) -> None:
    run_id = keeper.start("replay", REQUEST)
    started = keeper.current
    assert started is not None
    until(lambda: started.ready)
    with pytest.raises(BusyError):
        keeper.start("replay", REQUEST)
    assert keeper.command(run_id, "pause", None) is None
    with pytest.raises(ValueError, match="no lap 99"):
        keeper.command(run_id, "lap", 99)
    with pytest.raises(NotRunningError):
        keeper.command(uuid4(), "pause", None)
    keeper.command(run_id, "stop", None)
    until(lambda: not started.alive)
    with pytest.raises(NotRunningError):
        keeper.command(run_id, "pause", None)
    assert keeper.start("simulated", REQUEST) != run_id


def test_a_live_session_cannot_be_started() -> None:
    with pytest.raises(ValueError, match="only replay and simulated"):
        RunKeeper(Settings(), obedient).start("live", REQUEST)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("target", "why"), [(failing, "LookupError: no such race"), (dying, "code 3")]
)
def test_a_failure_says_why(target: Callable[..., None], why: str) -> None:
    keeper = RunKeeper(Settings(), target)
    keeper.start("replay", REQUEST)
    started = keeper.current
    assert started is not None
    until(lambda: started.error is not None)
    assert why in str(started.error)
    until(lambda: not started.alive)


class _Pipe:
    """A pipe with what was sent, which then breaks."""

    def __init__(self, *messages: dict[str, Any]) -> None:
        self._left = list(messages)

    def recv(self) -> dict[str, Any]:
        if not self._left:
            raise EOFError
        return self._left.pop(0)

    def send(self, _: Any) -> None:
        raise BrokenPipeError


def ended(pipe: _Pipe) -> str:
    orders = _Orders(pipe)
    with pytest.raises(StopRun):
        until(lambda: bool(orders.carry_out(_FakeRun())))  # type: ignore[arg-type,func-returns-value]
    return orders.ended


def test_a_run_left_alone_ends_as_interrupted() -> None:
    assert ended(_Pipe()) == INTERRUPTED
    assert ended(_Pipe({"id": "1", "do": "stop", "value": None})) == STOPPED
    assert ended(_Pipe({"id": "1", "do": "stop", "value": INTERRUPTED})) == INTERRUPTED


def test_an_order_that_makes_a_calculation_useless_is_noticed_while_it_waits() -> None:
    class Moving(_FakeRun):
        def leaves(self, do: str, value: Any) -> bool:
            return (do, value) == ("lap", 3)

        def obey(self, do: str, value: Any) -> None:
            """Goes there."""

    class Held(_Pipe):
        def recv(self) -> dict[str, Any]:
            if not self._left:
                time.sleep(60)
            return super().recv()

    run: Any = Moving()
    calm = _Orders(Held({"id": "1", "do": "pause", "value": None}))
    until(lambda: not calm._inbox.empty())
    assert not calm.hurry(run)
    orders = _Orders(Held({"id": "1", "do": "lap", "value": 3}))
    until(lambda: orders.hurry(run))
    orders.carry_out(run)
    assert not orders.hurry(run)
