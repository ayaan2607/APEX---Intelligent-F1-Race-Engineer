"""Ghost calculations in a process of their own, so that the API itself calculates nothing.

One worker process holds a :class:`apex.ghost.desk.GhostDesk`, which keeps the races it has
read. Jobs are carried out one at a time. The process starts with the first job and ends
with the API.
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from threading import Lock
from typing import Any, Protocol

from apex.core.clock import SystemClock
from apex.core.settings import Settings

JOB_TIMEOUT_S = 600.0
_desk: Any = None


class Desk(Protocol):
    """What the jobs need of a desk (:class:`apex.ghost.desk.GhostDesk`)."""

    def branch(self, event_id: str, lap: int) -> dict[str, Any]: ...  # noqa: D102
    def create(self, scenario: Any, plan_text: str | None = None) -> dict[str, Any]: ...  # noqa: D102
    def calculate(self, scenario_id: Any) -> dict[str, Any]: ...  # noqa: D102
    def revise(self, scenario_id: Any, **changes: Any) -> dict[str, Any]: ...  # noqa: D102
    def duplicate(self, scenario_id: Any, name: str = "") -> dict[str, Any]: ...  # noqa: D102
    def compare(self, scenario_ids: Any, robust: bool = True) -> dict[str, Any]: ...  # noqa: D102


def _start(settings: Settings) -> None:
    """Set up the worker: its own database connection and desk."""
    global _desk
    from apex.ghost.desk import GhostDesk
    from apex.ingestion.runs import code_version
    from apex.storage.db import create_engine_from_settings

    engine = create_engine_from_settings(settings)
    _desk = GhostDesk(engine, settings.data_dir, SystemClock().now, code_version(), lambda _: None)


def _job(name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    """Carry out one job in the worker."""
    return getattr(_desk, name)(*args, **kwargs)


class GhostJobs:
    """Hands ghost jobs to the worker process (or, in tests, to a desk directly).

    Args:
        settings: For the worker's database connection.
        desk: Use this desk in this process instead (tests).
    """

    def __init__(self, settings: Settings, desk: Desk | None = None) -> None:
        """Nothing starts until the first job."""
        self.settings = settings
        self.desk = desk
        self._pool: ProcessPoolExecutor | None = None
        self._lock = Lock()

    def _worker(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=_start,
                    initargs=(self.settings,),
                )
            return self._pool

    def do(self, name: str, *args: Any, **kwargs: Any) -> Any:
        """Carry out ``name`` on the desk and wait for it.

        Raises:
            ValueError, LookupError: as the desk does.
            TimeoutError: when it takes longer than :data:`JOB_TIMEOUT_S`.
        """
        if self.desk is not None:
            method: Callable[..., Any] = getattr(self.desk, name)
            return method(*args, **kwargs)
        return self._worker().submit(_job, name, args, kwargs).result(JOB_TIMEOUT_S)

    def close(self) -> None:
        """End the worker, if one was started."""
        with self._lock:
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
                self._pool = None


__all__ = ["JOB_TIMEOUT_S", "Desk", "GhostJobs"]
