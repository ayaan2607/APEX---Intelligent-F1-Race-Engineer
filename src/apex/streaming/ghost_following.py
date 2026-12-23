"""Ghosts that follow a run (decisions Q11 and Q12).

A ghost is asked for with a row in ``live.ghost_follow``, whoever started the run: the API, the
command line or ``--ghost``. The run looks for such rows between two steps of the race, so a
live run started from the command line needs no other way in, and nothing but starting and
ending a ghost can be asked.

:class:`GhostWatch` updates every followed ghost when its car completes a lap. The calculation
runs in a process of its own beside the race and the advice; a ghost still being calculated
when the next lap ends skips to the newest one. Only a run that does not wait for the clock
calculates on the spot, so that it can be repeated.
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field
from datetime import datetime
from multiprocessing import get_context, parent_process
from threading import Thread
from typing import Any

from sqlalchemy import Engine

from apex.core.clock import Clock
from apex.core.settings import Settings
from apex.features.feed import RaceFeed
from apex.ghost.desk import snapshot_json
from apex.ghost.follow import CannotFollowError
from apex.ghost.follower import Follower, Moment, plan_from
from apex.ghost.scenario import DEFAULT_ITERATIONS, DEFAULT_SEED, Checked, Plan, plan_text
from apex.ingestion.runs import code_version
from apex.storage.db import create_engine_from_settings
from apex.storage.repositories import ghosts
from apex.strategy.decision_runs import DecisionContext, decision_context
from apex.strategy.runs import total_laps

logger = logging.getLogger(__name__)

MAX_FOLLOWED = 3
LOOK_EVERY_S = 1.0
FOLLOWED = "followed"
SWITCHED_OFF = (
    "following ghosts is switched off: it missed targets in Milestone 34"
    " (APEX_FOLLOW_GHOSTS=true switches it on)"
)
SCENARIO_VERSION = 3
"""Format of a followed ghost's scenario."""


@dataclass(frozen=True)
class GhostAsked:
    """A ghost to start when its car has completed :attr:`lap`, written ``driver@lap=plan``."""

    driver_id: str
    lap: int
    plan: str

    @classmethod
    def read(cls, text: str) -> GhostAsked:
        """Read ``leclerc@20=now:hard``.

        Raises:
            ValueError: when it is written differently.
        """
        who, at, rest = text.partition("@")
        lap, equals, plan = rest.partition("=")
        if not (who and at and equals and lap.isdigit() and int(lap) >= 1):
            raise ValueError(
                f"{text!r}: write a ghost as driver@lap=plan, e.g. leclerc@20=now:hard"
            )
        plan_from(plan, int(lap))
        return cls(who, int(lap), plan)


@dataclass(frozen=True)
class _Task:
    """All a worker needs, so that a new one can take over."""

    key: uuid.UUID
    driver_id: str
    plan: str
    moment: Moment
    advised: Plan | None
    checked: Checked | None
    first_lap: int


@dataclass(frozen=True)
class _Answer:
    """What came of a task: a result, or why there is none."""

    result: dict[str, Any] | None = None
    snapshot: dict[str, Any] | None = None
    checked: Checked | None = None
    first_lap: int = 0
    refused: str | None = None
    ended: str | None = None
    waiting: str | None = None
    took_s: float = 0.0


class _Bench:
    """Where ghosts are calculated: the models of one race and the ghosts begun."""

    def __init__(self, context: DecisionContext, laps: int) -> None:
        self.context, self.laps = context, laps
        self.followers: dict[uuid.UUID, Follower] = {}

    @classmethod
    def load(cls, engine: Engine, settings: Settings, event_id: str, circuit_id: str) -> _Bench:
        context = decision_context(engine, settings.data_dir, int(event_id[:4]), lambda _: None)
        return cls(context, total_laps(context.window, event_id, circuit_id))

    def work(self, task: _Task) -> _Answer:
        """Begin the ghost if it is new, then bring it up to date."""
        started = time.perf_counter()
        follower = self.followers.get(task.key)
        if follower is None:
            follower = Follower(self.context, self.laps, task.driver_id, task.plan)
            follower.checked, follower.first_lap = task.checked, task.first_lap
        snapshot = None
        try:
            if follower.checked is None:
                snapshot = snapshot_json(follower.begin(task.moment))
            self.followers[task.key] = follower
            result = follower.update(task.moment, task.advised)
        except CannotFollowError as reason:
            self.followers.pop(task.key, None)
            if task.checked is None:
                return _Answer(refused=str(reason))
            return _Answer(ended=str(reason))
        except ValueError as reason:
            if task.checked is None:
                self.followers.pop(task.key, None)
                return _Answer(refused=str(reason))
            raise
        except LookupError as reason:
            if task.checked is None:
                self.followers.pop(task.key, None)
            return _Answer(waiting=str(reason))
        return _Answer(
            result,
            snapshot,
            follower.checked,
            follower.first_lap,
            took_s=time.perf_counter() - started,
        )


_BENCH: dict[str, _Bench] = {}


def _end_with_parent() -> None:
    parent = parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _set_up(settings: Settings, event_id: str, circuit_id: str) -> None:
    Thread(target=_end_with_parent, name="parent", daemon=True).start()
    engine = create_engine_from_settings(settings)
    try:
        _BENCH["one"] = _Bench.load(engine, settings, event_id, circuit_id)
    finally:
        engine.dispose()


def _work(task: _Task) -> _Answer:
    return _BENCH["one"].work(task)


@dataclass
class _Followed:
    """One ghost of the run."""

    key: uuid.UUID
    driver_id: str
    plan: str
    name: str
    scenario_id: uuid.UUID | None = None
    checked: Checked | None = None
    first_lap: int = 0
    lap: int = 0
    """The last lap handed to the worker."""
    reason: str | None = None
    running: Future[_Answer] | None = None
    moment: Moment | None = None
    asked_s: float = 0.0
    noticed: tuple[int, float] = (0, 0.0)
    """The newest lap seen and when."""


@dataclass
class GhostWatch:
    """The followed ghosts of one run.

    Args:
        engine, settings: Database and data directory.
        run_id, session_id, circuit_id: The run and its race.
        clock: Clock.
        at_once: Calculate on the spot instead of beside the race.
        planned: Ghosts to ask for at a lap.
        advised: The plan advised to a car, if any.
        doubt: Why the data are not good enough for a car (``None``: they are).
        waits: Seconds from noticing a lap to its stored result.
    """

    engine: Engine
    settings: Settings
    run_id: uuid.UUID
    session_id: str
    circuit_id: str
    clock: Clock
    at_once: bool
    planned: list[GhostAsked] = field(default_factory=list)
    advised: Callable[[str], Plan | None] = lambda _: None
    doubt: Callable[[tuple[str, ...]], str | None] = lambda _: None
    waits: list[float] = field(default_factory=list)
    took: list[float] = field(default_factory=list)
    _open: dict[uuid.UUID, _Followed] = field(default_factory=dict)
    _pool: ProcessPoolExecutor | None = None
    _bench: _Bench | None = None
    _looked: float = float("-inf")

    @property
    def event_id(self) -> str:
        """The race."""
        return self.session_id.rsplit("-", 1)[0]

    # Between two steps of the race -----------------------------------------------------

    def tend(self, feed: RaceFeed, now: datetime | None) -> None:
        """Take in what was asked and what was calculated; start what is due."""
        if now is None:
            return
        due = self._ask_planned(feed)
        if due or time.monotonic() - self._looked >= LOOK_EVERY_S:
            self._look()
        moment: Moment | None = None
        for one in list(self._open.values()):
            self._collect(one)
            if one.key not in self._open:
                continue
            car = feed.state.cars.get(one.driver_id)
            if car is None:
                self._end(one, "refused", f"{one.driver_id} did not enter this race")
                continue
            if car.retired_utc is not None:
                self._end(one, None, f"{one.driver_id} has retired")
                continue
            lap = car.laps_completed
            if lap > one.noticed[0]:
                one.noticed = (lap, time.monotonic())
            if one.running is not None or lap <= one.lap or lap < 1:
                continue
            doubt = self.doubt((one.driver_id,))
            if doubt is not None:
                self._wait(one, f"waiting for good data: {doubt}")
                continue
            if moment is None:
                moment = Moment(feed.table(), now, feed.track_status(), feed.retired())
            self._start(one, lap, moment)

    def _ask_planned(self, feed: RaceFeed) -> bool:
        ready = []
        for wish in self.planned:
            car = feed.state.cars.get(wish.driver_id)
            if car is not None and car.laps_completed >= wish.lap:
                ready.append(wish)
        for wish in ready:
            self.planned.remove(wish)
            now = self.clock.now()
            ghosts.ask_follow(self.engine, self.run_id, wish.driver_id, wish.plan, "", now)
        return bool(ready)

    def _look(self) -> None:
        self._looked = time.monotonic()
        for row in ghosts.follows(self.engine, self.run_id, open_only=True):
            key = row["ghost_follow_id"]
            one = self._open.get(key)
            if one is None:
                one = _Followed(key, row["driver_id"], row["plan"], row["name"])
                if len(self._open) >= MAX_FOLLOWED:
                    self._end(one, "refused", f"{MAX_FOLLOWED} ghosts are followed already")
                    continue
                self._open[key] = one
            if row["stop_asked"]:
                self._end(one, "ended", "ended on request")

    def _start(self, one: _Followed, lap: int, moment: Moment) -> None:
        one.lap, one.moment, one.asked_s = lap, moment, one.noticed[1]
        task = _Task(
            one.key,
            one.driver_id,
            one.plan,
            moment,
            self.advised(one.driver_id),
            one.checked,
            one.first_lap,
        )
        if self.at_once:
            if self._bench is None:
                self._bench = _Bench.load(
                    self.engine, self.settings, self.event_id, self.circuit_id
                )
            one.running = Future()
            one.running.set_result(self._bench.work(task))
            self._collect(one)
            return
        if self._pool is None:
            self._pool = ProcessPoolExecutor(
                1,
                get_context("spawn"),
                _set_up,
                (self.settings, self.event_id, self.circuit_id),
            )
        try:
            one.running = self._pool.submit(_work, task)
        except BrokenProcessPool:
            self._pool = None  # a new one starts with the next lap
            self._wait(one, "the calculation stopped unexpectedly; it is tried again")

    def _collect(self, one: _Followed) -> None:
        if one.running is None or not one.running.done():
            return
        running, one.running = one.running, None
        try:
            answer = running.result()
        except BrokenProcessPool:
            self._pool = None
            self._wait(one, "the calculation stopped unexpectedly; it is tried again")
            return
        except Exception as error:  # the race must go on
            logger.exception("a followed ghost failed")
            self._end(one, None, f"the calculation failed: {type(error).__name__}: {error}")
            return
        if answer.refused is not None or answer.ended is not None:
            self._end(one, None, answer.refused or answer.ended or "")
        elif answer.result is None:
            self._wait(one, f"waiting: {answer.waiting}")
        else:
            self._store(one, answer)

    # What is stored -----------------------------------------------------------------------

    def _store(self, one: _Followed, answer: _Answer) -> None:
        assert answer.result is not None
        assert one.moment is not None
        at = self.clock.now()
        if one.scenario_id is None:
            assert answer.checked is not None
            one.checked, one.first_lap = answer.checked, answer.first_lap
            plan = answer.checked.plan
            definition = {
                "version": SCENARIO_VERSION,
                "run_id": str(self.run_id),
                "driver_id": one.driver_id,
                "lap": one.first_lap,
                "plan": [list(stop) for stop in plan],
                "iterations": DEFAULT_ITERATIONS,
                "seed": DEFAULT_SEED,
            }
            one.scenario_id = ghosts.add_scenario(
                self.engine,
                {
                    "parent_id": None,
                    "run_id": self.run_id,
                    "session_id": self.session_id,
                    "driver_id": one.driver_id,
                    "branch_lap": one.first_lap,
                    "world": FOLLOWED,
                    "plan": definition["plan"],
                    "interventions": {},
                    "iterations": DEFAULT_ITERATIONS,
                    "seed": DEFAULT_SEED,
                    "name": one.name.strip()
                    or f"{one.driver_id} from lap {one.first_lap}: {plan_text(plan)}",
                    "scenario_version": SCENARIO_VERSION,
                    "definition_sha256": ghosts.sha256_of(definition),
                },
                at,
            )
        ghosts.add_result(
            self.engine,
            one.scenario_id,
            answer.snapshot or {"first_lap": one.first_lap},
            answer.result,
            code_version(),
            answer.took_s,
            at,
            (int(answer.result["lap"]), one.moment.now),
        )
        self.waits.append(time.monotonic() - one.asked_s)
        self.took.append(answer.took_s)
        one.reason = None
        ghosts.change_follow(
            self.engine,
            one.key,
            at,
            status="following",
            reason=None,
            ghost_scenario_id=one.scenario_id,
        )

    def _wait(self, one: _Followed, reason: str) -> None:
        if reason != one.reason:
            one.reason = reason
            ghosts.change_follow(self.engine, one.key, self.clock.now(), reason=reason)

    def _end(self, one: _Followed, status: str | None, reason: str) -> None:
        self._open.pop(one.key, None)
        status = status or ("refused" if one.scenario_id is None else "ended")
        ghosts.change_follow(self.engine, one.key, self.clock.now(), status=status, reason=reason)

    def end_all(self, reason: str) -> None:
        """Nothing is followed any more."""
        for one in list(self._open.values()):
            self._collect(one)
            if one.key in self._open:
                self._end(one, "ended", reason)

    def close(self, reason: str = "the run has ended") -> None:
        """End every ghost, those just asked for too, and the worker."""
        try:
            self._look()
            self.end_all(reason)
        finally:
            if self._pool is not None:
                self._pool.shutdown(wait=False, cancel_futures=True)
                self._pool = None


__all__ = ["FOLLOWED", "MAX_FOLLOWED", "SWITCHED_OFF", "GhostAsked", "GhostWatch"]
