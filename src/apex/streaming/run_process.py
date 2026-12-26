"""Runs started for somebody else, each in a process of its own (decision U4).

A calculation takes seconds and uses several cores. In a process of its own it cannot hold up
whoever started it. :class:`RunKeeper` starts one run at a time and passes commands to it; what
the race looks like is read from the database, so it outlives both processes.

The two are joined by a pipe. When the keeper is gone the pipe breaks, and the run ends itself
as ``interrupted``: nothing goes on that nobody can stop. Live sessions are never started
here; they belong to the command line, where the OpenF1 account is.
"""

from __future__ import annotations

import logging
import multiprocessing
import queue
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from threading import Lock, Thread
from typing import Any, Literal

from apex.core.clock import SystemClock
from apex.core.settings import Settings
from apex.core.threads import one_thread_per_library
from apex.recommendation.adviser import NoAdviceError
from apex.storage.db import create_engine_from_settings
from apex.streaming.advised_run import (
    COMPLETED,
    FAILED,
    INTERRUPTED,
    STOPPED,
    AdvisedRun,
    ReplayRun,
    RunRequest,
    StopRun,
    prepare_simulation,
)
from apex.streaming.race_replay import ReplayStatus

logger = logging.getLogger(__name__)

type Kind = Literal["replay", "simulated"]
KINDS: tuple[Kind, ...] = ("replay", "simulated")
END_WITHIN_S = 30.0
"""A run gets this long to end properly before its process is ended."""
_GONE = None


class BusyError(RuntimeError):
    """Another run is going on."""


class NotRunningError(RuntimeError):
    """The run is not going on, or was not started here."""


# The process of the run ---------------------------------------------------------------


class _Orders:
    """Commands from the keeper, carried out between two steps of the race."""

    def __init__(self, pipe: Any) -> None:
        self._pipe = pipe
        self._inbox: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self.stopping, self.ended = False, STOPPED
        self._waiting: list[dict[str, Any]] = []
        Thread(target=self._read, name="orders", daemon=True).start()

    def _read(self) -> None:
        try:
            while True:
                order = self._pipe.recv()
                self._waiting.append(order)
                self._inbox.put(order)
        except (EOFError, OSError):
            self._inbox.put(_GONE)

    def hurry(self, run: ReplayRun) -> bool:
        """Whether an order is waiting that makes a calculation going on useless."""
        return any(run.leaves(o["do"], o["value"]) for o in tuple(self._waiting))

    def carry_out(self, run: AdvisedRun) -> None:
        """Carry out what has arrived.

        Raises:
            StopRun: when the run is to end.
        """
        while not self._inbox.empty():
            order = self._inbox.get()
            if order is None:
                self.ended = INTERRUPTED
                raise StopRun
            self._waiting.remove(order)
            if order["do"] == "stop":
                self.stopping = True
                self.ended = order["value"] or STOPPED
            try:
                found = run.obey(order["do"], order["value"])
            except StopRun:
                self.tell({"answer": order["id"], "result": None})
                raise
            except (TypeError, ValueError, NoAdviceError) as error:
                self.tell({"answer": order["id"], "error": str(error)})
                continue
            self.tell({"answer": order["id"], "result": found and asdict(found)})

    def tell(self, message: dict[str, Any]) -> None:
        """Send something to the keeper, if it is still there."""
        try:
            self._pipe.send(message)
        except OSError:
            logger.warning("nobody is listening to this run any more")


@contextmanager
def _ended_properly(run: AdvisedRun, orders: _Orders) -> Iterator[Callable[[str], None]]:
    """Store how the run ended, whatever happens."""
    ended, why = COMPLETED, None

    def mark(how: str) -> None:
        nonlocal ended
        ended = how

    try:
        yield mark
    except StopRun:
        ended = orders.ended
    except BaseException as error:
        ended, why = FAILED, f"{type(error).__name__}: {error}"
        raise
    finally:
        run.close(ended, why)


def _main(
    pipe: Any, settings: Settings, kind: Kind, request: RunRequest, run_id: uuid.UUID
) -> None:
    """Run one race; the entry point of the process."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s run: %(message)s")
    orders = _Orders(pipe)
    engine = create_engine_from_settings(settings)
    try:
        if kind == "replay":
            replay = ReplayRun(engine, settings, request, SystemClock(), run_id=run_id)
            replay.hurried = lambda: orders.hurry(replay)
            orders.tell({"ready": True})
            with _ended_properly(replay, orders) as mark:
                status = replay.play(lambda: orders.carry_out(replay))
                if status is ReplayStatus.STOPPED and orders.stopping:
                    mark(orders.ended)
        else:
            simulation = prepare_simulation(
                engine, settings, request, SystemClock(), run_id=run_id
            )
            orders.tell({"ready": True})
            with _ended_properly(simulation.run, orders):
                simulation.play(lambda: orders.carry_out(simulation.run))
    except Exception as error:
        logger.exception("the run failed")
        orders.tell({"failed": f"{type(error).__name__}: {error}"})
    finally:
        engine.dispose()


# Whoever starts it ----------------------------------------------------------------------


@dataclass
class Started:
    """A run started here.

    Attributes:
        ready: The race and the models are loaded.
        error: Why it failed.
    """

    run_id: uuid.UUID
    kind: Kind
    request: RunRequest
    process: Any
    pipe: Any
    started_at: datetime
    ready: bool = False
    error: str | None = None
    answers: dict[str, Future[Any]] = field(default_factory=dict)

    @property
    def alive(self) -> bool:
        """Whether its process exists."""
        return bool(self.process.is_alive())


class RunKeeper:
    """Starts runs in processes of their own, one at a time.

    Args:
        settings: Settings handed to the process.
        target: Entry point of the process (tests give another one).
    """

    def __init__(self, settings: Settings, target: Callable[..., None] = _main) -> None:
        """Start without a run."""
        self._settings, self._target = settings, target
        self._lock = Lock()
        self._current: Started | None = None

    @property
    def current(self) -> Started | None:
        """The run started last, going on or not."""
        return self._current

    def start(self, kind: Kind, request: RunRequest) -> uuid.UUID:
        """Start a run and return its identity at once; loading takes some seconds.

        Raises:
            BusyError: while another run is going on.
            ValueError: for a kind that cannot be started here.
        """
        if kind not in KINDS:
            raise ValueError(f"only {' and '.join(KINDS)} runs can be started here")
        with self._lock:
            if self._current is not None and self._current.alive:
                raise BusyError("another run is going on: stop it first")
            one_thread_per_library()
            context = multiprocessing.get_context("spawn")
            ours, theirs = context.Pipe()
            run_id = uuid.uuid4()
            process = context.Process(
                target=self._target,
                args=(theirs, self._settings, kind, request, run_id),
                name=f"apex-run-{str(run_id)[:8]}",
            )
            process.start()
            theirs.close()  # so that the pipe breaks when the process ends
            run = self._current = Started(
                run_id, kind, request, process, ours, SystemClock().now()
            )
            Thread(target=self._listen, args=(run,), name="run-keeper", daemon=True).start()
            return run_id

    def command(self, run_id: uuid.UUID, do: str, value: Any, timeout_s: float = 30.0) -> Any:
        """Give a command and wait for the answer.

        Raises:
            NotRunningError: when the run has ended or was not started here.
            ValueError: when the run refuses, with its reason.
            TimeoutError: when it is still calculating; it carries the command out later.
        """
        run = self._current
        if run is None or run.run_id != run_id or not run.alive:
            raise NotRunningError("this run is not going on, or was not started here")
        key, answer = str(uuid.uuid4()), Future[Any]()
        run.answers[key] = answer
        try:
            run.pipe.send({"id": key, "do": do, "value": value})
        except OSError as error:
            raise NotRunningError("this run has just ended") from error
        return answer.result(timeout_s)

    def _listen(self, run: Started) -> None:
        try:
            while True:
                message = run.pipe.recv()
                if "ready" in message:
                    run.ready = True
                elif "failed" in message:
                    run.error = message["failed"]
                else:
                    answer = run.answers.pop(message["answer"], None)
                    if answer is None:
                        continue
                    if "error" in message:
                        answer.set_exception(ValueError(message["error"]))
                    else:
                        answer.set_result(message["result"])
        except (EOFError, OSError):
            pass
        run.process.join()
        if run.process.exitcode and run.error is None:
            run.error = f"its process ended with code {run.process.exitcode}"
        for answer in list(run.answers.values()):
            answer.set_exception(NotRunningError("the run has ended"))

    def close(self) -> None:
        """End the run going on, if any: it is stored as interrupted."""
        run = self._current
        if run is None or not run.alive:
            return
        try:
            run.pipe.send({"id": "", "do": "stop", "value": INTERRUPTED})
        except OSError:
            logger.info("the run was ending already")
        run.process.join(END_WITHIN_S)
        if run.alive:
            logger.warning("the run did not end in time; ending its process")
            run.process.terminate()
            run.process.join()


__all__ = ["KINDS", "BusyError", "Kind", "NotRunningError", "RunKeeper", "Started"]
