"""The ghost worker: a stuck or dead job must not take the next ghosts with it."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from apex.core.settings import Settings
from apex.streaming.ghost_jobs import GhostJobs, WorkerStoppedError


class _Desk:
    """Runs in the worker process."""

    def branch(self, event_id: str, lap: int) -> dict[str, Any]:
        if event_id == "slow":
            time.sleep(60)
        if event_id == "dies":
            os._exit(3)
        if event_id == "refused":
            raise ValueError("no such lap")
        if event_id == "missing":
            raise LookupError("no such race")
        if event_id == "odd":
            return {"cannot be sent": lambda: None}
        time.sleep(lap / 100)
        return {"event_id": event_id, "pid": os.getpid()}


def _desk(_settings: Settings) -> Any:
    return _Desk()


@pytest.fixture
def jobs() -> Iterator[GhostJobs]:
    found = GhostJobs(Settings(_env_file=None), timeout_s=30.0, make_desk=_desk)
    yield found
    found.close()


def test_one_worker_does_the_jobs_and_hands_on_refusals(jobs: GhostJobs) -> None:
    first = jobs.do("branch", "2024-01", 1)
    with pytest.raises(ValueError, match="no such lap"):
        jobs.do("branch", "refused", 1)
    with pytest.raises(LookupError, match="no such race"):
        jobs.do("branch", "missing", 1)
    with pytest.raises(RuntimeError, match="cannot be sent"):
        jobs.do("branch", "odd", 1)
    assert jobs.do("branch", "2024-01", 1)["pid"] == first["pid"] != os.getpid()


def test_a_job_that_takes_too_long_is_stopped_and_the_next_one_works(jobs: GhostJobs) -> None:
    before = jobs.do("branch", "2024-01", 1)["pid"]
    assert jobs._worker is not None
    stuck = jobs._worker[0]
    jobs.timeout_s = 0.5
    with pytest.raises(TimeoutError, match="stopped after"):
        jobs.do("branch", "slow", 1)
    assert not stuck.is_alive()
    jobs.timeout_s = 30.0
    assert jobs.do("branch", "2024-01", 1)["pid"] != before


def test_a_worker_that_dies_is_replaced(jobs: GhostJobs) -> None:
    with pytest.raises(WorkerStoppedError):
        jobs.do("branch", "dies", 1)
    assert jobs.do("branch", "2024-01", 1)["event_id"] == "2024-01"


def test_waiting_for_an_earlier_job_does_not_stop_it(jobs: GhostJobs) -> None:
    jobs.do("branch", "2024-01", 1)
    done: list[Any] = []
    long = threading.Thread(target=lambda: done.append(jobs.do("branch", "2024-02", 200)))
    long.start()
    time.sleep(0.3)
    jobs.timeout_s, usual = 0.2, jobs.timeout_s
    with pytest.raises(TimeoutError, match="earlier ghosts"):
        jobs.do("branch", "2024-01", 1)
    jobs.timeout_s = usual
    long.join(20)
    assert done
    assert done[0]["event_id"] == "2024-02"
