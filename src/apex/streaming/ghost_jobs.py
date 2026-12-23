"""Ghost calculations in a process of their own, so that the API itself calculates nothing.

One worker process holds a :class:`apex.ghost.desk.GhostDesk`, which keeps the races it has
read. Jobs are carried out one at a time. The process starts with the first job and ends
with the API. A job that takes too long is stopped by ending its process, and a process that
dies takes only its own job with it: the next job starts a new one (decision Q9).
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable
from contextlib import suppress
from multiprocessing.process import BaseProcess
from threading import Lock
from typing import Any, Protocol

from apex.core.clock import SystemClock
from apex.core.settings import Settings

JOB_TIMEOUT_S = 180.0
"""Time for one job, reading its race included; waiting for earlier jobs has the same limit."""


class WorkerStoppedError(RuntimeError):
    """The worker process ended before it answered."""


class Desk(Protocol):
    """What the jobs need of a desk (:class:`apex.ghost.desk.GhostDesk`)."""

    def branch(self, event_id: str, lap: int) -> dict[str, Any]: ...  # noqa: D102
    def create(self, scenario: Any, plan_text: str | None = None) -> dict[str, Any]: ...  # noqa: D102
    def calculate(self, scenario_id: Any) -> dict[str, Any]: ...  # noqa: D102
    def revise(self, scenario_id: Any, **changes: Any) -> dict[str, Any]: ...  # noqa: D102
    def duplicate(self, scenario_id: Any, name: str = "") -> dict[str, Any]: ...  # noqa: D102
    def compare(self, scenario_ids: Any, robust: bool = True) -> dict[str, Any]: ...  # noqa: D102


def _desk_of(settings: Settings) -> Desk:
    """The worker's own database connection and desk."""
    from apex.ghost.desk import GhostDesk
    from apex.ingestion.runs import code_version
    from apex.storage.db import create_engine_from_settings

    engine = create_engine_from_settings(settings)
    return GhostDesk(engine, settings.data_dir, SystemClock().now, code_version(), lambda _: None)


def _work(pipe: Any, make_desk: Callable[[Settings], Desk], settings: Settings) -> None:
    """The worker: carry out jobs from ``pipe`` until it closes."""
    desk = make_desk(settings)
    while True:
        try:
            name, args, kwargs = pipe.recv()
        except (EOFError, OSError):
            return
        try:
            answer = (True, getattr(desk, name)(*args, **kwargs))
        except Exception as error:  # handed to the caller, who raises it
            answer = (False, error)
        try:
            pipe.send(answer)
        except (AttributeError, TypeError, ValueError) as error:  # cannot be sent
            pipe.send((False, RuntimeError(f"{name}: {answer[1]!r} ({error})")))


class GhostJobs:
    """Hands ghost jobs to the worker process (or, in tests, to a desk directly).

    Args:
        settings: For the worker's database connection.
        desk: Use this desk in this process instead (tests).
    """

    def __init__(
        self,
        settings: Settings,
        desk: Desk | None = None,
        *,
        timeout_s: float = JOB_TIMEOUT_S,
        make_desk: Callable[[Settings], Desk] = _desk_of,
    ) -> None:
        """Nothing starts until the first job."""
        self.settings = settings
        self.desk = desk
        self.timeout_s = timeout_s
        self._make_desk = make_desk
        self._worker: tuple[BaseProcess, Any] | None = None
        self._turn = Lock()

    def _start(self) -> tuple[BaseProcess, Any]:
        if self._worker is None or not self._worker[0].is_alive():
            self._stop()
            context = multiprocessing.get_context("spawn")
            ours, theirs = context.Pipe()
            process = context.Process(
                target=_work,
                args=(theirs, self._make_desk, self.settings),
                name="apex-ghosts",
                daemon=True,
            )
            process.start()
            theirs.close()
            self._worker = (process, ours)
        return self._worker

    def _stop(self) -> None:
        """End the worker process, whatever it is doing."""
        if self._worker is None:
            return
        process, pipe = self._worker
        self._worker = None
        if process.is_alive():
            process.kill()
        process.join(5.0)
        with suppress(OSError):
            pipe.close()

    def do(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """Carry out ``name`` on the desk and wait for it.

        Raises:
            ValueError, LookupError: as the desk does.
            TimeoutError: when the job, or waiting for earlier ones, takes longer than
                ``timeout_s``. A job that takes too long is stopped.
            WorkerStoppedError: when the worker process died; the next job starts a new one.
        """
        if self.desk is not None:
            method: Callable[..., Any] = getattr(self.desk, name)
            return method(*args, **kwargs)
        if not self._turn.acquire(timeout=self.timeout_s):
            raise TimeoutError("earlier ghosts are still being calculated")
        try:
            _, pipe = self._start()
            try:
                pipe.send((name, args, kwargs))
                if not pipe.poll(self.timeout_s):
                    self._stop()
                    raise TimeoutError(f"stopped after {self.timeout_s:.0f} s")
                good, answer = pipe.recv()
            except (EOFError, BrokenPipeError, ConnectionError) as error:
                self._stop()
                raise WorkerStoppedError("the ghost calculation stopped unexpectedly") from error
        finally:
            self._turn.release()
        if not good:
            raise answer
        return answer

    def close(self) -> None:
        """End the worker, if one was started."""
        self._stop()


__all__ = ["JOB_TIMEOUT_S", "Desk", "GhostJobs", "WorkerStoppedError"]
