"""Advice and alerts along the way of a race (decisions R4, R5, V1 to V4).

The same listener follows a :class:`~apex.streaming.race_replay.RaceReplay` and a
:class:`~apex.streaming.live_session.LiveSession`.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, select

from apex.domain.events import EventEnvelope
from apex.domain.events.types import EventType
from apex.features.feed import RaceFeed
from apex.features.laps import SessionContext
from apex.racestate.state import RaceState
from apex.recommendation.adviser import Adviser
from apex.recommendation.alerts import (
    CHANCE,
    DATA_PROBLEM,
    PACE_LOSS,
    PIT_NOW,
    THREAT,
    TRACK,
    TRACK_TEXT,
    AlertBook,
    AlertConfig,
    AlertNotice,
    advice_alerts,
    data_alert,
    event_alerts,
    rain_alert,
    rival_alerts,
    track_alert,
)
from apex.recommendation.desk import EXPIRED, FOLLOWED, WITHDRAWN, AdviceDesk, StatusChange
from apex.recommendation.record import CAR, ISSUED, TEAM, Dropped, Recommendation
from apex.recommendation.triggers import GREEN, LAP, WAIT, Watcher
from apex.storage import schema
from apex.storage.repositories.event_log import load_session_events
from apex.streaming.race_replay import Tick
from apex.streaming.workers import AtOnce, Worker

CORRECTED = timedelta(seconds=0.5)
"""A crossing time that moves by more than this makes earlier advice wrong."""
STALE = timedelta(minutes=2)
"""What became known longer ago than this is no news any more, e.g. after an outage."""
PATIENCE = timedelta(seconds=10)
"""Advice survives an interruption of the data this long."""
DATA_BACK = "data complete again"
PREDICTED = (THREAT, CHANCE, PACE_LOSS)


@dataclass
class Subject:
    """Who is advised: one car, or a team's two cars."""

    drivers: tuple[str, ...]
    team_id: str | None = None
    watcher: Watcher = field(init=False)

    def __post_init__(self) -> None:
        """Start watching."""
        if len(self.drivers) != (1 if self.team_id is None else 2):
            raise ValueError("a car is one driver, a team is two")
        self.restart()

    def restart(self) -> None:
        """Forget everything seen."""
        self.watcher = Watcher(self.drivers)


@dataclass
class _Request:
    """Advice asked for: why, and when the first message that called for it arrived."""

    triggers: tuple[str, ...]
    asked_at: datetime

    def joined(self, later: _Request) -> _Request:
        """Both requests answered at once."""
        new = tuple(t for t in later.triggers if t not in self.triggers)
        return _Request(self.triggers + new, min(self.asked_at, later.asked_at))


type _Known = dict[str, tuple[int, datetime | None, Any, Any, Any]]
"""Per car: last lap, when it ended, stint number, compound, tyre age at its start."""


def _value(found: Any) -> Any:
    return getattr(found, "value", None)


def _known(state: RaceState, drivers: Iterable[str]) -> _Known:
    out: _Known = {}
    for driver in drivers:
        car = state.cars.get(driver)
        if car is not None:
            out[driver] = (
                car.laps_completed,
                car.line_times.get(car.laps_completed),
                _value(car.stint_number),
                _value(car.compound),
                _value(car.tyre_age_at_stint_start),
            )
    return out


def corrections(before: _Known, state: RaceState) -> list[str]:
    """What was known before and is different now: corrected data, not news (decision V2)."""
    out = []
    for driver, (lap, ended, stint, compound, age) in before.items():
        car = state.cars.get(driver)
        if car is None:
            continue
        now = car.line_times.get(lap)
        if ended is not None and (now is None or abs(now - ended) > CORRECTED):
            out.append(f"lap {lap} of {driver}")
        if stint is not None and _value(car.stint_number) == stint:
            tyres = (_value(car.compound), _value(car.tyre_age_at_stint_start))
            if any(a is not None and a != b for a, b in zip((compound, age), tyres, strict=True)):
                out.append(f"tyres of {driver}")
    return out


class _Follow:
    """Everything kept for one subject."""

    def __init__(self, subject: Subject, listener: AdviceListener) -> None:
        self.subject = subject
        self.last_record: Recommendation | None = None
        self.last_change: StatusChange | None = None
        self.book = AlertBook(listener.on_alert)
        self.desk = AdviceDesk(self._status(listener))
        self.restart()

    def _status(self, listener: AdviceListener) -> Callable[[StatusChange], None]:
        def changed(change: StatusChange) -> None:
            listener.on_status(change)
            self.last_change = change
            if change.status in (FOLLOWED, WITHDRAWN):
                self.book.end(change.at, change.reason, self.subject.watcher.lap, PIT_NOW)

        return changed

    def restart(self) -> None:
        self.subject.restart()
        self.forget()

    def forget(self) -> None:
        """Keep what the watcher has seen but start without advice and alerts."""
        self.book.restart()
        self.desk.restart()
        self.waiting: _Request | None = None
        self.last_record = self.last_change = None
        self.known: _Known = {}
        self.doubt_since: datetime | None = None
        self.distrusted = False


class AdviceListener:
    """Turns triggers into recommendations and alerts while a race goes on (decision V1).

    Advice is calculated by a worker from a frozen copy of the race. With several subjects
    they take turns.

    Args:
        adviser: Models and settings.
        subjects: Who is advised.
        on_advice: Receives each recommendation as it is issued.
        laps: First and last lap (completed by our car) to advise on.
        worker: Where advice is calculated (default: on the spot).
        on_status: Receives every change of the status of a recommendation.
        on_alert: Receives every alert as it is raised and as it ends.
        config: Thresholds of the predicted alerts.

    Attributes:
        gate: Asked before advising: why the data is not good enough for these cars, or
            ``None``. Live mode sets it; a replay has no such doubts.
        forgiving: A calculation that fails gives a record without advice instead of an
            error. Live mode sets it: a session must go on.
        stats: Calculations started and dropped, and corrections noticed.
        waits: Seconds from the first message that called for advice to the advice.
        took: Computing time of each calculation in seconds.
    """

    def __init__(
        self,
        adviser: Adviser,
        subjects: Sequence[Subject],
        on_advice: Callable[[Recommendation], None],
        laps: tuple[int, int] | None = None,
        worker: Worker | None = None,
        on_status: Callable[[StatusChange], None] = lambda _: None,
        on_alert: Callable[[AlertNotice], None] = lambda _: None,
        config: AlertConfig | None = None,
    ) -> None:
        """Advise ``subjects`` from now on."""
        self.adviser, self.subjects, self.on_advice = adviser, list(subjects), on_advice
        self.laps = laps or (1, adviser.total_laps - 2)
        self.worker: Worker = worker or AtOnce()
        self.on_status, self.on_alert = on_status, on_alert
        self.config = config or AlertConfig()
        self.gate: Callable[[tuple[str, ...]], str | None] | None = None
        self.forgiving = False
        self.stats: Counter[str] = Counter()
        self.waits: list[float] = []
        self.took: list[float] = []
        self._follows = [_Follow(s, self) for s in self.subjects]
        self._running: tuple[_Follow, _Request] | None = None

    # The race moves on ---------------------------------------------------------

    def restart(self) -> None:
        """The replay starts again."""
        self._give_up()
        for follow in self._follows:
            follow.restart()

    def before(self, feed: RaceFeed, moment: datetime, skipping: bool) -> None:
        """Answer what has waited long enough before later events arrive."""
        for follow in self._follows:
            watcher = follow.subject.watcher
            due = watcher.due
            if due is not None and due < moment:
                triggers = watcher.take(completed=False)
                if not skipping:
                    self._ask(feed, follow, due, _Request(triggers, due - WAIT))
            if not skipping and watcher.lap:
                self._check_data(feed, follow, moment)
                follow.desk.advance(moment)
                follow.book.advance(moment, watcher.lap)
        if not skipping:
            self.poll(feed, moment)

    def after(self, feed: RaceFeed, tick: Tick) -> None:
        """Look for news; ask for advice at once when our car completed a lap."""
        for follow in self._follows:
            if tick.skipping:
                follow.forget()
            self._news(feed, follow, tick)

    def poll(self, feed: RaceFeed, now: datetime) -> None:
        """Take in a finished calculation, then start the next one."""
        done = self.worker.poll(now)
        if done is None or self._running is None:
            return
        (follow, request), self._running = self._running, None
        self.took.append(done.took_s)
        self._deliver(feed, follow, request, done.record, now)
        for other in self._follows:
            if other.waiting is not None and self._running is None:
                waiting, other.waiting = other.waiting, None
                self._start(feed, other, now, waiting)

    def finish(self, now: datetime) -> None:
        """The session is over: nothing is in force any more."""
        self._give_up()
        self.worker.close()
        for follow in self._follows:
            follow.desk.end(EXPIRED, "the session is over", now)
            follow.book.end(now, "the session is over", follow.subject.watcher.lap)

    def interrupt(self, now: datetime, reason: str) -> None:
        """Playback moves elsewhere: end what is in force."""
        self._give_up()
        for follow in self._follows:
            follow.desk.end(EXPIRED, reason, now)
            follow.book.end(now, reason, follow.subject.watcher.lap)

    def ask_now(self, feed: RaceFeed, now: datetime) -> None:
        """Advise on the race as it is, without waiting for our car's next lap."""
        for follow in self._follows:
            if follow.subject.watcher.lap:
                self._ask(feed, follow, now, _Request((MOVED,), now), urgent=True)

    # What people see -------------------------------------------------------------

    @property
    def calculating(self) -> bool:
        """Whether advice is being calculated."""
        return self._running is not None

    def overview(self, run_id: uuid.UUID) -> list[dict[str, Any]]:
        """For each subject the advice in force, or why there is none, and the open alerts."""
        return [_overview(follow, run_id) for follow in self._follows]

    # News ------------------------------------------------------------------------

    def _news(self, feed: RaceFeed, follow: _Follow, tick: Tick) -> None:
        watcher, now, state = follow.subject.watcher, tick.moment, feed.state
        near, status = watcher.near(state), watcher.status
        completed = watcher.observe(state, feed.track_status(), tick.events, now)
        if tick.skipping or not watcher.lap:
            if completed:
                watcher.take(completed=True)
            return
        ours, lap = follow.subject.drivers, watcher.lap
        fresh = [e for e in tick.events if now - e.available_at_utc <= STALE]
        if watcher.status != status:
            follow.book.end(now, f"now {watcher.status}", lap, TRACK)
            follow.book.raise_(track_alert(watcher.status, status, lap, now))
        for alert in event_alerts(fresh, near, ours, lap, now):
            follow.book.raise_(alert)
        rain = rain_alert(fresh, lap, now)
        if rain is not None:
            follow.book.raise_(rain)
        for event in fresh:
            if event.driver_id not in ours or event.driver_id is None:
                continue
            if event.event_type is EventType.LAP_COMPLETED:
                follow.desk.lap_over(event.driver_id, now)
            elif event.event_type is EventType.PIT_ENTRY:
                follow.desk.pitted(event.driver_id, event.lap or lap + 1, now)
                self._give_up(follow)
        wrong = corrections(follow.known, state)
        follow.known = _known(state, near)
        if wrong and (follow.desk.current is not None or self._is_running(follow)):
            self.stats["corrections"] += 1
            reason = f"data corrected: {', '.join(wrong)}"
            follow.desk.distrust(reason, now)
            if not completed:
                asked = now if watcher.due is None else watcher.due - WAIT
                triggers = (*watcher.take(completed=False), reason)
                self._ask(feed, follow, now, _Request(triggers, asked), urgent=True)
        if completed:
            asked = now if watcher.due is None else watcher.due - WAIT
            request = _Request(watcher.take(completed=True), asked)
            self._ask(feed, follow, now, request, urgent=True)

    def _check_data(self, feed: RaceFeed, follow: _Follow, now: datetime) -> None:
        """End the advice when the data stay unfit for it; ask again once they are back."""
        doubt = self.gate(follow.subject.drivers) if self.gate is not None else None
        lap = follow.subject.watcher.lap
        if doubt is None:
            follow.doubt_since = None
            if follow.distrusted:
                follow.distrusted = False
                follow.book.end(now, DATA_BACK, lap, DATA_PROBLEM)
                self._ask(feed, follow, now, _Request((DATA_BACK,), now))
            return
        follow.doubt_since = follow.doubt_since or now
        if now - follow.doubt_since >= PATIENCE and not follow.distrusted:
            follow.distrusted = True
            self._give_up(follow)
            follow.desk.distrust(doubt, now)
            if self.laps[0] <= lap <= self.laps[1]:
                follow.book.raise_(data_alert("feed", doubt, lap, now))

    # Calculations ------------------------------------------------------------------

    def _is_running(self, follow: _Follow) -> bool:
        return self._running is not None and self._running[0] is follow

    def _give_up(self, follow: _Follow | None = None) -> None:
        """Drop the calculation under way (of ``follow``) and what waits behind it."""
        for one in self._follows:
            if follow in (None, one):
                one.waiting = None
        if self._running is not None and follow in (None, self._running[0]):
            self.worker.drop()
            self._running = None
            self.stats["dropped"] += 1

    def _ask(
        self,
        feed: RaceFeed,
        follow: _Follow,
        now: datetime,
        request: _Request,
        urgent: bool = False,
    ) -> None:
        """Get advice for the race as it is ``now``.

        Args:
            feed: The race.
            follow: Who is advised.
            now: Race time.
            request: Why.
            urgent: A calculation under way for the same cars is out of date.
        """
        watcher = follow.subject.watcher
        lap, lead = watcher.lap, watcher.lead
        if lead is None or not self.laps[0] <= lap <= self.laps[1]:
            if lap > self.laps[1]:
                self._give_up(follow)
                follow.desk.end(EXPIRED, "no more advice from this lap on", now)
            return
        conditions = {*TRACK_TEXT, *(t for t in request.triggers if t.startswith(GREEN))}
        urgent = urgent or any(t in conditions for t in request.triggers)
        if follow.waiting is not None:
            request, follow.waiting = follow.waiting.joined(request), None
        if self._is_running(follow) and urgent:
            assert self._running is not None
            # The message that started it is still unanswered, unless it was about another lap.
            if LAP not in request.triggers:
                request = self._running[1].joined(request)
            self._give_up(follow)
        if self._running is not None:
            follow.waiting = request
            return
        self._start(feed, follow, now, request)

    def _start(self, feed: RaceFeed, follow: _Follow, now: datetime, request: _Request) -> None:
        subject, adviser, triggers = follow.subject, self.adviser, request.triggers
        lead = subject.watcher.lead
        assert lead is not None
        doubt = self.gate(subject.drivers) if self.gate is not None else None
        kind = CAR if subject.team_id is None else TEAM
        cars = (lead, *(d for d in subject.drivers if d != lead))
        if doubt is not None:
            record = adviser.withhold(feed, kind, subject.team_id, cars, now, triggers, doubt)
            self._deliver(feed, follow, request, record, now)
            return
        race, previous, forgiving = feed.frozen(), follow.desk.previous, self.forgiving

        def job(check: Callable[[], None]) -> Recommendation:
            try:
                if subject.team_id is None:
                    return adviser.car(race, lead, now, triggers, previous, check)
                one, two = subject.drivers
                return adviser.team(
                    race, subject.team_id, (one, two), lead, now, triggers, previous, check
                )
            except Dropped:
                raise
            except Exception as error:
                if not forgiving:
                    raise
                reason = f"the calculation failed: {type(error).__name__}: {error}"
                return adviser.withhold(race, kind, subject.team_id, cars, now, triggers, reason)

        self.stats["calculations"] += 1
        self._running = (follow, request)
        self.worker.submit(job, now)
        self.poll(feed, now)

    def _deliver(
        self,
        feed: RaceFeed,
        follow: _Follow,
        request: _Request,
        record: Recommendation,
        now: datetime,
    ) -> None:
        desk, book, lap = follow.desk, follow.book, follow.subject.watcher.lap
        follow.last_record = record
        self.on_advice(record)
        desk.issue(record, feed.state, request.asked_at, now)
        if record.status != ISSUED:
            for kind in (PIT_NOW, *PREDICTED):
                book.end(now, f"no advice: {record.withheld_reason}", lap, kind)
            return
        self.waits.append((now - request.asked_at).total_seconds())
        until = desk.valid_until
        alerts = advice_alerts(record, now, desk.act_by, until)
        alerts += rival_alerts(record, now, until, self.config)
        keys = {a.key for a in alerts}
        for kind in (PIT_NOW, *PREDICTED):
            book.keep_only(kind, keys, now, lap)
        for alert in alerts:
            book.raise_(alert)


def _iso(at: datetime | None) -> str | None:
    return None if at is None else at.isoformat()


def _why_none(follow: _Follow) -> str:
    """Why no advice is in force."""
    last, change = follow.last_record, follow.last_change
    if last is not None and last.withheld_reason is not None:
        return last.withheld_reason
    if change is not None:
        return f"{change.status.replace('_', ' ')}: {change.reason}"
    return "no advice calculated yet"


def _overview(follow: _Follow, run_id: uuid.UUID) -> dict[str, Any]:
    desk, record = follow.desk, follow.desk.current
    advice = None
    if record is not None:
        advice = {**record.content(), "recommendation_id": str(record.recommendation_id(run_id))}
    return {
        "drivers": list(follow.subject.drivers),
        "team_id": follow.subject.team_id,
        "advice": advice,
        "no_advice_because": _why_none(follow) if record is None else None,
        "valid_until": _iso(desk.valid_until),
        "act_by": _iso(desk.act_by),
        "alerts": [
            {
                **{n: getattr(a, n) for n in ("kind", "driver_id", "urgency", "basis", "lap")},
                "at": a.raised_at.isoformat(),
                "text": a.text,
                "reason": a.reason,
            }
            for a in follow.book.open.values()
        ],
    }


MOVED = "playback moved here"
"""Why advice is asked for after a jump."""


@dataclass(frozen=True)
class StoredRace:
    """A race's events and static facts."""

    events: list[EventEnvelope]
    context: SessionContext

    @property
    def drivers(self) -> list[str]:
        """Entered drivers."""
        return sorted(self.context.teams)


def load_race(engine: Engine, event_id: str) -> StoredRace:
    """Load a stored race.

    Raises:
        LookupError: when its events are not stored.
    """
    session_id = f"{event_id}-R"
    entry, event = schema.session_entry, schema.event
    with engine.connect() as connection:
        events = load_session_events(connection, session_id)
        teams = {
            str(d): str(t)
            for d, t in connection.execute(
                select(entry.c.driver_id, entry.c.team_id).where(entry.c.session_id == session_id)
            )
        }
        circuit = connection.execute(
            select(event.c.circuit_id).where(event.c.event_id == event_id)
        ).scalar()
    if not events or circuit is None:
        raise LookupError(f"no stored events for {session_id}")
    return StoredRace(
        events, SessionContext(session_id, int(event_id[:4]), str(circuit), "R", teams)
    )


__all__ = [
    "AdviceListener",
    "StoredRace",
    "Subject",
    "corrections",
    "load_race",
]
