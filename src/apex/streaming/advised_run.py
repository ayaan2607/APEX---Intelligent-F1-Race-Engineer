"""One run of a race with advice, its storage and its picture (decision U3).

Replays, simulations, recordings and live sessions are all started and stored here, whoever
asks for them: the command line and the API run the same code, so they give the same advice.

* :class:`AdvisedRun` keeps what every run has: who is advised, storage and the picture.
* :class:`ReplayRun` plays a stored race back and can be paused, moved and sped up.
* :class:`FeedRun` follows a feed: OpenF1, the simulator or a recording.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from threading import Event, Thread
from typing import Any, Protocol

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from apex.core.clock import Clock
from apex.core.settings import Settings
from apex.domain.enums import EventMode, SessionType
from apex.features.feed import LiveFeed, RaceFeed
from apex.features.laps import SessionContext
from apex.ghost.scenario import Plan
from apex.ingestion.live_events import EventChanges, LiveTiming
from apex.ingestion.live_setup import LiveTarget, stored_target
from apex.ingestion.runs import code_version
from apex.racestate.state import state_hash
from apex.recommendation import store
from apex.recommendation.adviser import load_adviser, plans_advised
from apex.recommendation.alerts import AlertNotice
from apex.recommendation.desk import StatusChange
from apex.recommendation.record import ISSUED, Recommendation
from apex.recommendation.what_if import WhatIf, parse_plan, what_if
from apex.storage.db import is_outage
from apex.storage.repositories.event_log import events_sha256
from apex.storage.repositories.live_advice import ChangeWriter
from apex.storage.repositories.live_runs import EventWriter, start_run, update_run
from apex.storage.repositories.run_boards import keep_alive, open_board, show_board
from apex.streaming.advised_replay import AdviceListener, StoredRace, Subject, load_race
from apex.streaming.ghost_following import SWITCHED_OFF, GhostAsked, GhostWatch
from apex.streaming.live_eval import JOIN_AFTER, JOINED, SCENARIOS, faults_of
from apex.streaming.live_health import LoggedProblem
from apex.streaming.live_recording import Header, Recorder
from apex.streaming.live_session import LiveSession
from apex.streaming.live_simulation import SimulationResult, simulate
from apex.streaming.live_simulator import Faults, SimulatedOpenF1, stored_records, without
from apex.streaming.race_replay import RaceReplay, ReplayStatus, Tick
from apex.streaming.run_board import build_board
from apex.streaming.workers import AtOnce, Job, Worker, worker_for

logger = logging.getLogger(__name__)

SAVE_EVERY = timedelta(seconds=10)
BEFORE_START = timedelta(minutes=2)
"""How long before the scheduled start a simulation begins to keep time."""
SHOW_EVERY_S = 0.5
"""The picture is stored at most this often (seconds of real time)."""
SHOW_IDLE_EVERY_S = 1.0
"""A replay stores its picture this often even if nothing happens: its clock runs."""
ALIVE_EVERY_S = 2.0
RETRY_EVERY_S = 5.0
"""How often a feed looks whether an unreachable database is back."""
GIVE_UP_AFTER_S = 120.0
"""How long the end of a feed waits for the database before what is left is lost."""
COMPLETED, STOPPED, INTERRUPTED, FAILED = "completed", "stopped", "interrupted", "failed"


@dataclass(frozen=True)
class RunRequest:
    """What to run, for whom and how.

    Attributes:
        event_id: The race.
        driver_id, team_id: Who is advised: one car, both cars of a team, or nobody.
        from_lap, to_lap: First and last lap with advice (``None``: as far as possible).
        speed: Race seconds per second (``None``: without waiting).
        fault, seed: What goes wrong in a simulation.
        delay_s: Race time a calculation takes in a simulation that does not wait.
        started_by: ``command line`` or ``dashboard``.
        store: Whether anything is stored.
        ghosts: Ghosts to follow from a lap on, each ``driver@lap=plan``.
        start_lap: Lap on which a replay begins (``None``: ``from_lap``). Unlike
            ``from_lap`` it leaves advice possible on the laps before it.
    """

    event_id: str
    driver_id: str | None = None
    team_id: str | None = None
    from_lap: int = 1
    to_lap: int | None = None
    speed: float | None = None
    fault: str = "clean"
    seed: int = 1
    delay_s: float = 4.0
    started_by: str = "command line"
    store: bool = True
    ghosts: tuple[str, ...] = ()
    start_lap: int | None = None

    def __post_init__(self) -> None:
        """Refuse what cannot be run.

        Raises:
            ValueError: with the reason.
        """
        if self.driver_id is not None and self.team_id is not None:
            raise ValueError("advise one car or one team, not both")
        if self.speed is not None and not 0 < self.speed <= 1000:
            raise ValueError("the speed must be positive and at most 1000")
        if self.from_lap < 1 or (self.to_lap is not None and self.to_lap < self.from_lap):
            raise ValueError("the laps with advice must start at 1 or later and not end before")
        if self.fault not in SCENARIOS:
            raise ValueError(f"unknown fault; one of: {', '.join(SCENARIOS)}")
        if self.ghosts and not self.store:
            raise ValueError("followed ghosts are stored: they need a run that is stored")
        for ghost in self.ghosts:
            GhostAsked.read(ghost)

    def subject(self, teams: Mapping[str, str]) -> Subject | None:
        """Who is advised, checked against the entry list.

        Raises:
            LookupError: when they did not enter.
        """
        if self.team_id is not None:
            cars = sorted(d for d, t in teams.items() if t == self.team_id)
            if len(cars) != 2:
                names = ", ".join(sorted(set(teams.values())))
                raise LookupError(f"{self.team_id} entered {len(cars)} car(s); teams: {names}")
            return Subject((cars[0], cars[1]), self.team_id)
        if self.driver_id is None:
            return None
        if self.driver_id not in teams:
            names = ", ".join(sorted(teams))
            raise LookupError(f"{self.driver_id} did not enter; drivers: {names}")
        return Subject((self.driver_id,))


class Audience(Protocol):
    """Is told what happens, e.g. to print it."""

    def on_advice(self, record: Recommendation) -> None:
        """A recommendation was issued or withheld."""

    def on_status(self, mode: EventMode, change: StatusChange) -> None:
        """A recommendation got another status."""

    def on_alert(self, mode: EventMode, notice: AlertNotice) -> None:
        """An alert was raised or ended."""

    def on_problem(self, mode: EventMode, entry: LoggedProblem) -> None:
        """The data got a problem, or got rid of one."""


class Silent:
    """An audience that does nothing."""

    def on_advice(self, record: Recommendation) -> None:
        """Nothing."""

    def on_status(self, mode: EventMode, change: StatusChange) -> None:
        """Nothing."""

    def on_alert(self, mode: EventMode, notice: AlertNotice) -> None:
        """Nothing."""

    def on_problem(self, mode: EventMode, entry: LoggedProblem) -> None:
        """Nothing."""


class StopRun(Exception):  # noqa: N818 - not an error
    """The run is to end now."""


class _Announcing:
    """A worker that shows the race as it is before a calculation holds it up."""

    def __init__(self, worker: Worker, announce: Callable[[], object]) -> None:
        self._worker, self._announce = worker, announce
        self.poll, self.drop, self.close = worker.poll, worker.drop, worker.close

    def submit(self, job: Job, now: datetime) -> None:
        self._announce()
        self._worker.submit(job, now)


class AdvisedRun:
    """Advice, storage and picture of one run.

    Args:
        engine: Database.
        settings: Settings (data directory).
        request: What to run.
        mode: How the race reaches APEX.
        context: The session.
        clock: Clock.
        worker: Where advice is calculated.
        audience: Is told what happens.
        run_id: Identity of the run (default: a new one).
        stored: Further columns of ``live.live_run``.

    Attributes:
        patient: Go on while the database cannot be reached and store later. A feed cannot be
            repeated; a replay can, and stops.
        outages: Times the database could not be reached.
    """

    patient = False

    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        request: RunRequest,
        mode: EventMode,
        context: SessionContext,
        clock: Clock,
        worker: Worker,
        audience: Audience | None = None,
        run_id: uuid.UUID | None = None,
        stored: Mapping[str, Any] | None = None,
    ) -> None:
        """Store the beginning of the run and load the models."""
        subject = request.subject(context.teams)
        self.run_id = run_id or uuid.uuid4()
        self.request, self.mode, self.context, self.clock = request, mode, context, clock
        self.counts: Counter[str] = Counter()
        self.alerts = 0
        self.listener: AdviceListener | None = None
        self.last_lap = 0
        self._engine, self._settings = engine, settings
        self._audience: Audience = audience or Silent()
        self._version = code_version()
        self._changes = ChangeWriter(engine, self.run_id)
        self._saved: datetime | None = None
        self._shown = float("-inf")
        self._unsaved: list[Recommendation] = []
        self._retry_at = float("-inf")
        self._out = False
        self.outages = 0
        if request.ghosts and not settings.follow_ghosts:
            raise ValueError(SWITCHED_OFF)
        self._over = Event()
        self._plans: dict[str, Plan] = {}
        self.ghosts: GhostWatch | None = None
        if request.store:
            started = clock.now()
            start_run(
                engine,
                {
                    "run_id": self.run_id,
                    "session_id": context.session_id,
                    "mode": mode.value,
                    "started_at": started,
                    "code_version": self._version,
                    **(stored or {}),
                },
            )
            open_board(engine, self.run_id, asdict(request), started)
            Thread(target=self._stay_alive, name="alive", daemon=True).start()
        if request.store and settings.follow_ghosts:
            self.ghosts = GhostWatch(
                engine,
                settings,
                self.run_id,
                context.session_id,
                context.circuit_id,
                clock,
                at_once=request.speed is None and mode is not EventMode.LIVE,
                planned=[GhostAsked.read(g) for g in request.ghosts],
                advised=self._plans.get,
            )
        if subject is not None:
            try:
                self.listener = self._advise(subject, worker)
            except BaseException as error:
                self._end(FAILED, f"{type(error).__name__}: {error}")
                raise

    def _advise(self, subject: Subject, worker: Worker) -> AdviceListener:
        event_id = self.context.session_id.rsplit("-", 1)[0]
        adviser = load_adviser(
            self._engine, self._settings.data_dir, event_id, self.context.circuit_id, self.mode
        )
        adviser.start_helper()
        self.last_lap = self.request.to_lap or adviser.total_laps - 2
        listener = AdviceListener(
            adviser,
            [subject],
            self._advice,
            (self.request.from_lap, self.last_lap),
            _Announcing(worker, lambda: self.show(force=True)),
            self._status,
            self._alert,
        )
        listener.forgiving = self.mode is EventMode.LIVE
        return listener

    # What is told and stored ---------------------------------------------------------

    def _advice(self, record: Recommendation) -> None:
        self._audience.on_advice(record)
        for driver in record.drivers:
            self._plans.pop(driver, None)
        if record.status == ISSUED:
            self._plans.update(plans_advised(record))
        self.counts[record.status] += 1
        if self.request.store:
            self._unsaved.append(record)
            self._write(self._save_advice)

    def _status(self, change: StatusChange) -> None:
        self._audience.on_status(self.mode, change)
        if self.request.store:
            self._changes.add_status(
                {
                    "recommendation_id": change.record.recommendation_id(self.run_id),
                    "status": change.status,
                    "at": change.at,
                    "reason": change.reason,
                    "asked_at": change.asked_at,
                    "valid_until": change.valid_until,
                    "act_by": change.act_by,
                }
            )

    def _alert(self, notice: AlertNotice) -> None:
        self._audience.on_alert(self.mode, notice)
        self.alerts += notice.raised
        if self.request.store:
            alert = notice.alert
            names = ("kind", "about", "driver_id", "urgency", "basis", "lap", "valid_until")
            record = alert.record
            self._changes.add_alert(
                alert.key,
                notice.raised,
                {
                    **{name: getattr(alert, name) for name in names},
                    "at": notice.at,
                    "text": alert.text,
                    "reason": notice.reason,
                    "detail": alert.detail,
                    "recommendation_id": record and record.recommendation_id(self.run_id),
                },
            )

    def _save_advice(self) -> None:
        if self._unsaved:
            store.save(self._engine, self.run_id, self._unsaved, self._version, self.clock)
            self._unsaved = []

    def _flush(self) -> None:
        """Write what has been kept; alerts refer to advice, so advice comes first."""
        self._save_advice()
        self._changes.flush()

    def _write(self, write: Callable[[], object]) -> bool:
        """Write to the database; say whether that was possible.

        While the database cannot be reached, a :attr:`patient` run goes on: what has to be
        stored stays kept, and the next write is tried after :data:`RETRY_EVERY_S`.
        """
        if time.monotonic() < self._retry_at:
            return False
        try:
            write()
        except SQLAlchemyError as error:
            if not (self.patient and is_outage(error)):
                raise
            self._retry_at = time.monotonic() + RETRY_EVERY_S
            if not self._out:
                self._out = True
                self.outages += 1
                logger.warning("the database cannot be reached; the run goes on without it")
            return False
        if self._out:
            self._out = False
            logger.warning("the database is back")
        return True

    def _insist(self, write: Callable[[], object]) -> None:
        """Write, waiting for the database if need be.

        Raises:
            SQLAlchemyError: when it has not come back in time.
        """
        until = time.monotonic() + GIVE_UP_AFTER_S
        while not self._write(write):
            if time.monotonic() >= until:
                write()
                return
            time.sleep(0.2)

    def _stay_alive(self) -> None:
        while not self._over.wait(ALIVE_EVERY_S):
            try:
                keep_alive(self._engine, self.run_id, self.clock.now())
            except SQLAlchemyError:
                continue  # the run itself notices when the database is gone

    # What a run provides ---------------------------------------------------------------

    @property
    def feed(self) -> RaceFeed:
        """The race."""
        raise NotImplementedError

    @property
    def now(self) -> datetime | None:
        """Race time."""
        raise NotImplementedError

    def playback(self) -> dict[str, Any]:
        """Status and speed, and whether it can be paused and moved."""
        raise NotImplementedError

    def stats(self) -> dict[str, Any]:
        """Counts worth keeping."""
        return {}

    def problems(self) -> list[dict[str, Any]]:
        """Every data problem so far; open ones have no ``until``."""
        return []

    def results(self) -> dict[str, Any]:
        """Further columns of ``live.live_run`` known at the end."""
        return {"final_state_hash": state_hash(self.feed.state)}

    def tend_ghosts(self) -> None:
        """Bring the followed ghosts up to date; called between two steps of the race."""
        ghosts = self.ghosts
        if ghosts is not None:
            self._write(lambda: ghosts.tend(self.feed, self.now))

    # Picture and summary ---------------------------------------------------------------

    def show(self, force: bool = False) -> bool:
        """Store what the race looks like now; say whether the picture is up to date.

        Args:
            force: Even if that was done a moment ago.
        """
        if not self.request.store:
            return True
        if not force and time.monotonic() - self._shown < SHOW_EVERY_S:
            return False
        if time.monotonic() < self._retry_at:
            return False
        board = build_board(
            self.feed,
            self.listener,
            self.run_id,
            now=self.now,
            playback=self.playback(),
            problems=[p for p in self.problems() if p["until"] is None],
        )

        def write() -> None:
            self._flush()
            show_board(self._engine, self.run_id, board, self.clock.now())

        if not self._write(write):
            return False
        self._shown = time.monotonic()
        return True

    def save(self) -> None:
        """Store counts and problems, at most every ten seconds."""
        now = self.clock.now()
        due = self._saved is None or now - self._saved >= SAVE_EVERY
        if self.request.store and due and self._write(lambda: self._update(now, {})):
            self._saved = now

    def _update(self, now: datetime, stats: Mapping[str, Any], **values: Any) -> None:
        self._flush()
        told = {**self.stats(), **self.advice_stats(), "saved_at": now.isoformat(), **stats}
        update_run(
            self._engine,
            self.run_id,
            {"stats": told, "problems": self.problems(), **values},
        )

    def advice_stats(self) -> dict[str, Any]:
        """How long advice took, in race time."""
        if self.listener is None:
            return {}
        waits = sorted(self.listener.waits)
        return {
            **{f"advice_{k}": v for k, v in self.listener.stats.items()},
            "advice_wait_s": {
                "median": waits[len(waits) // 2],
                "p95": waits[int(len(waits) * 0.95)],
                "slowest": waits[-1],
            }
            if waits
            else None,
        }

    def close(self, ended: str = COMPLETED, error: str | None = None) -> None:
        """End the advice, stop the models' helper and store the rest."""
        try:
            if self.listener is not None:
                try:
                    if self.now is not None:
                        self.listener.finish(self.now)
                finally:
                    self.listener.adviser.close()
            if self.ghosts is not None:
                self._insist(self.ghosts.close)
            self.show(force=True)
        finally:
            self._end(ended, error)

    def _end(self, ended: str, error: str | None) -> None:
        self._over.set()
        if self.request.store:
            now = self.clock.now()
            values = {} if self.now is None else self.results()
            told = {"ended": ended, "error": error}
            self._insist(lambda: self._update(now, told, finished_at=now, **values))

    def obey(self, do: str, value: Any = None) -> WhatIf | None:
        """Carry out one command, given while the run goes on.

        Args:
            do: ``what_if`` or ``stop``; a replay knows more.
            value: The plan.

        Raises:
            StopRun: to end the run.
            ValueError, NoAdviceError: when that is not possible.
        """
        if do == "stop":
            raise StopRun
        if do == "what_if":
            return self.what_if(str(value))
        raise ValueError(f"{do} is not possible here: only a replay can be controlled")

    def what_if(self, plan: str) -> WhatIf:
        """Simulate another plan for the advised car from here (HYPOTHETICAL).

        Raises:
            ValueError, NoAdviceError: when that is not possible.
        """
        if self.listener is None or self.request.driver_id is None or self.now is None:
            raise ValueError("what-if needs one advised car and a race under way")
        return what_if(
            self.listener.adviser, self.feed, self.request.driver_id, parse_plan(plan), self.now
        )


class _Shown:
    """Passes everything on to the adviser's listener and notes that the race moved."""

    def __init__(self, run: ReplayRun) -> None:
        self._run = run

    def restart(self) -> None:
        if self._run.listener is not None:
            self._run.listener.restart()

    def before(self, feed: RaceFeed, moment: datetime, skipping: bool) -> None:
        if self._run.listener is not None:
            self._run.listener.before(feed, moment, skipping)

    def after(self, feed: RaceFeed, tick: Tick) -> None:
        if self._run.listener is not None:
            self._run.listener.after(feed, tick)
        self._run.changed = True


class ReplayRun(AdvisedRun):
    """A stored race played back (always ``replay``)."""

    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        request: RunRequest,
        clock: Clock,
        audience: Audience | None = None,
        run_id: uuid.UUID | None = None,
    ) -> None:
        """Load the race and the models and go to the lap playback begins on."""
        race: StoredRace = load_race(engine, request.event_id)
        self.changed = True
        self.hurried: Callable[[], bool] = lambda: False
        """Whether somebody waits for something that makes a calculation going on useless."""
        self._asking = False
        self.replay = RaceReplay(race.events, race.context, race.drivers, _Shown(self))
        super().__init__(
            engine,
            settings,
            request,
            EventMode.REPLAY,
            race.context,
            clock,
            AtOnce(lambda: self.hurried()),
            audience,
            run_id,
        )
        try:
            self.replay.seek_lap((request.start_lap or request.from_lap) - 1)
            self._asking = request.start_lap is not None
        except BaseException as error:
            self.close(FAILED, f"{type(error).__name__}: {error}")
            raise

    @property
    def feed(self) -> RaceFeed:
        """The race."""
        return self.replay.feed

    @property
    def now(self) -> datetime | None:
        """Race time."""
        return self.replay.now

    def playback(self) -> dict[str, Any]:
        """Status, speed and what can be controlled."""
        return {
            "status": self.replay.status.value,
            "speed": self.replay.speed,
            "can_pause": True,
            "can_move": True,
            "last_lap": self.replay.last_lap,
            "clock_utc": None if self.replay.clock is None else self.replay.clock.isoformat(),
        }

    def leaves(self, do: str, value: Any) -> bool:
        """Whether carrying out a command makes a calculation going on useless."""
        return do == "stop" or (
            do == "lap" and isinstance(value, int) and 0 <= value <= self.replay.last_lap
        )

    def move_to(self, lap: int) -> None:
        """Go to the end of ``lap``; what is in force ends first.

        Raises:
            ValueError: when the race has no such lap.
        """
        self.replay.step_after(lap)  # nothing ends when there is no such lap
        if self.listener is not None and self.now is not None:
            self.listener.interrupt(self.now, "playback moved")
        if self.ghosts is not None:
            self.ghosts.end_all("playback moved")
        self.replay.seek_lap(lap)
        self._asking = True

    def _advise_here(self) -> None:
        """Make the call for the moment jumped to.

        Playing on, a car behind the leader ends its lap within seconds and is advised then.
        """
        self._asking = False
        if self.listener is None or self.now is None:
            return
        behind = all(s.watcher.lap < self.replay.lap for s in self.listener.subjects)
        if behind and self.replay.status is ReplayStatus.PLAYING:
            return
        self.listener.ask_now(self.feed, self.now)
        self.changed = True

    def obey(self, do: str, value: Any = None) -> WhatIf | None:
        """Carry out ``pause``, ``resume``, ``speed``, ``lap``, ``what_if`` or ``stop``.

        Raises:
            ValueError, NoAdviceError: when that is not possible.
        """
        if do == "what_if":
            return self.what_if(str(value))
        if do == "pause":
            self.replay.pause()
        elif do == "resume":
            self.replay.resume()
        elif do == "speed":
            self.replay.set_speed(None if value is None else float(value))
        elif do == "lap":
            self.move_to(int(value))
        elif do == "stop":
            self.replay.stop()
        else:
            raise ValueError(f"unknown command: {do}")
        self.show(force=True)
        return None

    def play(self, control: Callable[[], None] = lambda: None) -> ReplayStatus:
        """Play until the last lap with advice (if one was given), the end, or a stop.

        Args:
            control: Called between steps and while waiting; may control the replay.
        """

        def between(replay: RaceReplay) -> None:
            control()
            if self._asking and replay.status is not ReplayStatus.STOPPED:
                self._advise_here()
            self.tend_ghosts()
            playing = replay.status is ReplayStatus.PLAYING
            idle = playing and time.monotonic() - self._shown >= SHOW_IDLE_EVERY_S
            if (self.changed or idle) and self.show():
                self.changed = False
            self.save()
            if self._advice_is_over():
                replay.stop()

        return self.replay.play(self.request.speed, between)

    def _advice_is_over(self) -> bool:
        if self.listener is None or self.request.to_lap is None:
            return False
        return all(s.watcher.lap > self.last_lap for s in self.listener.subjects)


class FeedRun(AdvisedRun):
    """A session followed on a feed: live, simulated or recorded."""

    patient = True

    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        request: RunRequest,
        mode: EventMode,
        target: LiveTarget,
        clock: Clock,
        worker: Worker,
        audience: Audience | None = None,
        run_id: uuid.UUID | None = None,
        faults: str | None = None,
        record: bool = True,
    ) -> None:
        """Prepare everything; nothing has arrived yet."""
        request.subject(target.context.teams)  # refuse before a recording is begun
        self.run_id = run_id or uuid.uuid4()
        self.recorder: Recorder | None = None
        self.behind_s: float | None = None
        recording = None
        if record and request.store:
            self.recorder = self._recorder(settings, target, mode, clock.now(), faults)
            recording = self.recorder.path.relative_to(settings.data_dir).as_posix()
        self._writer = EventWriter(engine, self.run_id)
        timing = LiveTiming(
            target.context.session_id,
            target.session_key,
            SessionType(target.context.session_type),
            target.numbers,
            target.start,
            mode,
        )
        self.session = LiveSession(
            timing,
            LiveFeed(target.context, sorted(target.context.teams)),
            record=self.recorder,
            on_problem=lambda entry: self._audience.on_problem(mode, entry),
            on_events=self._keep if request.store else None,
        )
        stored = {
            "provider_session_key": target.session_key,
            "faults": faults,
            "recording": recording,
        }
        try:
            super().__init__(
                engine,
                settings,
                request,
                mode,
                target.context,
                clock,
                worker,
                audience,
                self.run_id,
                stored,
            )
        except BaseException:
            if self.recorder is not None:
                self.recorder.__exit__()
            raise
        if self.listener is not None:
            self.session.listener = self.listener
            self.listener.gate = self.session.why_no_advice
        if self.ghosts is not None:
            self.ghosts.doubt = self.session.why_no_advice

    def _recorder(
        self,
        settings: Settings,
        target: LiveTarget,
        mode: EventMode,
        started: datetime,
        faults: str | None,
    ) -> Recorder:
        session_id = target.context.session_id
        name = f"{started:%Y%m%dT%H%M%S}-{mode.value}-{str(self.run_id)[:8]}.jsonl.gz"
        return Recorder(
            settings.data_dir / "raw" / "openf1_live" / session_id / name,
            Header(
                session_id=session_id,
                session_key=target.session_key,
                mode=mode.value,
                drivers=dict(target.numbers),
                teams=dict(target.context.teams),
                circuit_id=target.context.circuit_id,
                scheduled_start=target.start,
                started=started,
                code_version=code_version(),
                faults=faults,
            ),
        )

    def _keep(self, changes: EventChanges, at: datetime) -> None:
        self._writer.add(changes.changed, changes.withdrawn, at)

    @property
    def feed(self) -> RaceFeed:
        """The race."""
        return self.session.feed

    @property
    def now(self) -> datetime | None:
        """Race time."""
        return self.session.now

    def playback(self) -> dict[str, Any]:
        """Status and speed; a feed can only be left."""
        link = self.session.link
        return {
            "status": "playing" if link.up else "disconnected",
            "speed": self.request.speed,
            "can_pause": False,
            "can_move": False,
            "caught_up": link.caught_up,
        }

    def stats(self) -> dict[str, Any]:
        """Messages, requests and records."""
        session, last = self.session, self.session.last_message
        return {
            **session.stats,
            **{f"records_{k}": v for k, v in session.timing.counts().items()},
            "records_ignored": dict(session.timing.stats),
            "last_message_utc": last and last.isoformat(),
            "message_behind_s": self.behind_s,
            "database_outages": self.outages,
        }

    def problems(self) -> list[dict[str, Any]]:
        """Every data problem so far."""
        return [
            {
                "kind": e.problem.kind,
                "subject": e.problem.subject,
                "detail": e.problem.detail,
                "since": e.since.isoformat(),
                "until": e.until and e.until.isoformat(),
            }
            for e in self.session.health.entries
        ]

    def results(self) -> dict[str, Any]:
        """Hashes of the final state and of the events."""
        return {
            **super().results(),
            "events_sha256": events_sha256(self.session.timing.events),
        }

    def _flush(self) -> None:
        self._writer.flush()
        super()._flush()

    def step(self) -> None:
        """To be called often: store what is new when it is due."""
        self.tend_ghosts()
        self.show()
        self.save()

    def close(self, ended: str = COMPLETED, error: str | None = None) -> None:
        """End recording, advice and storage."""
        if self.recorder is not None:
            self.recorder.__exit__()
        super().close(ended, error)


@dataclass
class Simulation:
    """A stored race ready to be sent as if it were live (always ``simulated``)."""

    run: FeedRun
    server: SimulatedOpenF1
    faults: Faults
    join_after: timedelta = timedelta(0)
    begins: datetime | None = None
    """The hour of messages before this moment is sent without waiting."""

    def play(self, control: Callable[[], None] = lambda: None) -> SimulationResult:
        """Send the whole race.

        Args:
            control: Called before every message and while waiting; may raise
                :class:`StopRun`.
        """
        wait = pace(self.run.request.speed, control, begins=self.begins)

        def step(at: datetime) -> None:
            self.run.step()
            wait(at)

        return simulate(self.run.session, self.server, self.faults, step, self.join_after)


def prepare_simulation(
    engine: Engine,
    settings: Settings,
    request: RunRequest,
    clock: Clock,
    audience: Audience | None = None,
    run_id: uuid.UUID | None = None,
) -> Simulation:
    """Load a stored race and the models for a simulation."""
    stored = load_race(engine, request.event_id)
    records = stored_records(engine, settings.data_dir, stored.context.session_id)
    whole = SimulatedOpenF1(records)
    faults = faults_of(request.fault, request.seed, (whole.end - whole.begin).total_seconds())
    server = SimulatedOpenF1(without(records, faults))
    target = stored_target(engine, stored.context, server.session_key)
    run = FeedRun(
        engine,
        settings,
        request,
        EventMode.SIMULATED,
        target,
        clock,
        worker_for(request.speed, request.delay_s),
        audience,
        run_id,
        None if request.fault == "clean" else f"{request.fault}, seed {request.seed}",
    )
    late = JOIN_AFTER if request.fault == JOINED else timedelta(0)
    begins = target.start and target.start - BEFORE_START
    return Simulation(run, server, faults, late, begins)


def pace(
    speed: float | None,
    control: Callable[[], None] = lambda: None,
    sleep: Callable[[float], None] = time.sleep,
    begins: datetime | None = None,
) -> Callable[[datetime], None]:
    """Waits until race time is due at ``speed``, looking at ``control`` meanwhile.

    What comes before ``begins`` is not waited for.
    """
    begun: list[tuple[datetime, float]] = []

    def wait(at: datetime) -> None:
        control()
        if speed is None or (begins is not None and at < begins):
            return
        if not begun:
            begun.append((at, time.monotonic()))
        due = begun[0][1] + (at - begun[0][0]).total_seconds() / speed
        while (left := due - time.monotonic()) > 0:
            sleep(min(left, 0.2))
            control()

    return wait


__all__ = [
    "COMPLETED",
    "FAILED",
    "INTERRUPTED",
    "STOPPED",
    "AdvisedRun",
    "Audience",
    "FeedRun",
    "ReplayRun",
    "RunRequest",
    "Silent",
    "Simulation",
    "StopRun",
    "pace",
    "prepare_simulation",
]
