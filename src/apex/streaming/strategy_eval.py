"""How live advice behaves on the simulated feed (decision V7).

Three questions, three kinds of run with the registered models:

* :func:`repeat`: a race with a bad feed is played twice with a fixed calculation time. Are the
  advice, its history and the alerts the same, and how many alerts are there?
* :func:`measure`: the race waits for every calculation as long as it really takes. How long is
  it from the message to the advice? To be run alone on the machine.
* :func:`in_real_time`: a part of the race at its true speed, with the connection, the race and
  the calculations in threads of their own. How far does the race picture fall behind?

Everything here is SIMULATED.
"""

from __future__ import annotations

import hashlib
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any

import numpy as np
from sqlalchemy import Engine, select

from apex.domain.enums import EventMode, SessionType
from apex.domain.events import EventEnvelope, EventType
from apex.features.feed import LiveFeed
from apex.ingestion.historical_events import car_numbers
from apex.ingestion.live_events import LiveTiming
from apex.recommendation.adviser import Adviser, load_adviser
from apex.recommendation.alerts import AlertConfig, AlertNotice
from apex.recommendation.desk import StatusChange
from apex.recommendation.record import ISSUED, Recommendation
from apex.storage import schema
from apex.streaming.advised_replay import AdviceListener, StoredRace, Subject, load_race
from apex.streaming.live_eval import DELAYED, faults_of
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_session import LiveSession
from apex.streaming.live_simulation import simulate
from apex.streaming.live_simulator import Faults, Records, SimulatedOpenF1, deliver, stored_records
from apex.streaming.workers import Beside, InRaceTime, Worker

FIXED = timedelta(seconds=4)
CAR_LIMIT_S, TEAM_LIMIT_S = 5.0, 10.0
MAX_BEHIND_S = 1.0
MAX_ALERTS_PER_LAP = 1.0
PLACES = 10


@dataclass
class _Case:
    """One race, ready to be sent."""

    race: StoredRace
    records: Records
    numbers: Mapping[int, str]
    adviser: Adviser
    subject: tuple[tuple[str, ...], str | None]


class _Run:
    """One session with advice, and everything it said."""

    def __init__(self, case: _Case, worker: Worker) -> None:
        self.advice: list[Recommendation] = []
        self.statuses: list[StatusChange] = []
        self.notices: list[AlertNotice] = []
        drivers, team = case.subject
        self._drivers = drivers
        self.listener = AdviceListener(
            case.adviser,
            [Subject(drivers, team)],
            self.advice.append,
            worker=worker,
            on_status=self.statuses.append,
            on_alert=self.notices.append,
            config=AlertConfig(),
        )
        self.server = SimulatedOpenF1(case.records)
        timing = LiveTiming(
            case.race.context.session_id,
            self.server.session_key,
            SessionType.R,
            case.numbers,
            None,
            EventMode.SIMULATED,
        )
        self.session = LiveSession(
            timing, LiveFeed(case.race.context, case.race.drivers), listener=self.listener
        )
        self.listener.gate = self.session.why_no_advice

    def finish(self) -> None:
        """The session is over."""
        assert self.session.now is not None
        self.listener.finish(self.session.now)

    def digest(self) -> str:
        """Identifies everything that was said, and when."""
        out = hashlib.sha256()
        for record in self.advice:
            out.update(record.content_sha256().encode())
        for c in self.statuses:
            out.update(repr((c.record.lap, c.status, c.at, c.reason, c.valid_until)).encode())
        for n in self.notices:
            out.update(repr((n.raised, n.at, n.reason, n.alert.key, n.alert.text)).encode())
        return out.hexdigest()

    def numbers(self) -> dict[str, Any]:
        """Alerts and calculations of the run."""
        issued = [r for r in self.advice if r.status == ISSUED]
        cars = self.session.feed.state.cars
        raised = Counter(n.alert.kind for n in self.notices if n.raised)
        return {
            "issued": len(issued),
            "withheld": len(self.advice) - len(issued),
            "car_laps": sum(cars[d].laps_completed for d in self._drivers if d in cars),
            "alerts": raised.total(),
            "alerts_by_kind": dict(raised),
            "statuses": dict(Counter(c.status for c in self.statuses)),
            "stats": dict(self.listener.stats),
            "waits": [round(w, 2) for w in self.listener.waits],
            "took": [round(t, 2) for t in self.listener.took],
        }


def finisher(engine: Engine, event_id: str, race: StoredRace) -> str:
    """One of the first ten cars of the result, another place in every race."""
    table = schema.session_result
    query = (
        select(table.c.driver_id)
        .where(table.c.session_id == f"{event_id}-R", table.c.position <= PLACES)
        .order_by(table.c.position)
    )
    with engine.connect() as connection:
        classified = [str(row.driver_id) for row in connection.execute(query)]
    found = [d for d in classified if d in race.context.teams]
    return found[int(event_id[-2:]) * 3 % len(found)]


def prepare_case(engine: Engine, data_dir: Path, event_id: str, team: bool) -> _Case:
    """Load a stored race and its models.

    Raises:
        LookupError: when something needed is not stored.
    """
    race = load_race(engine, event_id)
    session_id = race.context.session_id
    with engine.connect() as connection:
        numbers = car_numbers(connection, session_id)
    driver = finisher(engine, event_id, race)
    subject: tuple[tuple[str, ...], str | None] = ((driver,), None)
    if team:
        team_id = race.context.teams[driver]
        cars = [d for d in race.drivers if race.context.teams[d] == team_id]
        if len(cars) != 2:
            raise LookupError(f"{team_id} entered {len(cars)} car(s) in {event_id}")
        subject = (tuple(cars), team_id)
    records = stored_records(engine, data_dir, session_id)
    circuit = race.context.circuit_id
    adviser = load_adviser(engine, data_dir, event_id, circuit, EventMode.SIMULATED)
    return _Case(race, records, numbers, adviser, subject)


def _about(case: _Case, kind: str) -> dict[str, Any]:
    drivers, team = case.subject
    return {
        "event_id": case.race.context.session_id.removesuffix("-R"),
        "kind": kind,
        "team": team,
        "drivers": list(drivers),
    }


def repeat(engine: Engine, data_dir: Path, event_id: str, team: bool = False) -> dict[str, Any]:
    """Play a race with a bad feed twice."""
    case = prepare_case(engine, data_dir, event_id, team)
    seed = int(event_id.replace("-", ""))
    runs = []
    for _ in range(2):
        run = _Run(case, InRaceTime(FIXED))
        length = (run.server.end - run.server.begin).total_seconds()
        simulate(run.session, run.server, faults_of(DELAYED, seed, length))
        run.finish()
        runs.append(run)
    one, two = runs
    return {**_about(case, "repeat"), "same": one.digest() == two.digest(), **one.numbers()}


def measure(engine: Engine, data_dir: Path, event_id: str, team: bool = False) -> dict[str, Any]:
    """Play a race in which every calculation takes as long as it really does."""
    case = prepare_case(engine, data_dir, event_id, team)
    case.adviser.start_helper()
    try:
        run = _Run(case, InRaceTime())
        simulate(run.session, run.server, Faults())
        run.finish()
    finally:
        case.adviser.close()
    return {**_about(case, "measure"), **run.numbers()}


class _RaceClock:
    """Race time, moving as fast as real time."""

    def __init__(self, start: datetime) -> None:
        self._start, self._begun = start, time.monotonic()

    def now(self) -> datetime:
        return self._start + timedelta(seconds=time.monotonic() - self._begun)


class _Sender:
    """Sends the messages of a race from a thread, each at its time."""

    def __init__(self, runner: LiveRunner, server: SimulatedOpenF1, clock: _RaceClock) -> None:
        begin = clock.now()
        self._items = [d for d in deliver(server, Faults()) if d.arrival >= begin]
        self._runner, self._clock = runner, clock
        self._stopped = Event()
        self._thread = Thread(target=self._send, name="simulated feed")

    def _send(self) -> None:
        self._runner.on_link(True, "connected", self._clock.now())
        for item in self._items:
            left = (item.arrival - self._clock.now()).total_seconds()
            if self._stopped.wait(max(0.0, left)):
                return
            message = item.message
            self._runner.on_record(message.topic, dict(message.record), self._clock.now())

    def start(self) -> None:
        """Connect."""
        self._thread.start()

    def stop(self) -> None:
        """Disconnect."""
        self._stopped.set()
        self._thread.join()


def partway(events: Sequence[EventEnvelope], share: float) -> datetime:
    """The time after ``share`` of the racing, from the first completed lap to the last.

    The stored records begin long before the race, so their own span says nothing about it.

    Raises:
        LookupError: when no lap was completed.
    """
    laps = [e.available_at_utc for e in events if e.event_type is EventType.LAP_COMPLETED]
    if not laps:
        raise LookupError("no completed laps")
    return min(laps) + share * (max(laps) - min(laps))


def in_real_time(
    engine: Engine,
    data_dir: Path,
    event_id: str,
    team: bool = False,
    share: float = 0.3,
    minutes: float = 15.0,
) -> dict[str, Any]:
    """Follow ``minutes`` of a race at its true speed, starting after ``share`` of its laps."""
    case = prepare_case(engine, data_dir, event_id, team)
    case.adviser.start_helper()
    try:
        run = _Run(case, Beside())
        server = run.server
        start = partway(case.race.events, share)
        clock = _RaceClock(start.astimezone(UTC))
        runner = LiveRunner(run.session, lambda t: server.query(t, clock.now()), clock)
        runner.run(_Sender(runner, server, clock), until=start + timedelta(minutes=minutes))
        run.finish()
    finally:
        case.adviser.close()
    return {**_about(case, "real time"), "behind_s": round(runner.behind_s, 3), **run.numbers()}


def summarise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Results of all runs against the targets of the Milestone 19 plan."""
    out: dict[str, Any] = {}
    repeated = [r for r in rows if r["kind"] == "repeat"]
    if repeated:
        car_laps = sum(r["car_laps"] for r in repeated)
        alerts = sum(r["alerts"] for r in repeated)
        kinds: Counter[str] = Counter()
        for r in repeated:
            kinds.update(r["alerts_by_kind"])
        same = sum(bool(r["same"]) for r in repeated)
        out["repeatable"] = {"runs": len(repeated), "same": same, "met": same == len(repeated)}
        per_lap = alerts / max(car_laps, 1)
        out["alerts"] = {
            "per_car_and_lap": round(per_lap, 3),
            "most_in_one_race": max(
                round(r["alerts"] / max(r["car_laps"], 1), 3) for r in repeated
            ),
            "by_kind": dict(kinds.most_common()),
            "met": per_lap <= MAX_ALERTS_PER_LAP,
        }
    timed = [r for r in rows if r["kind"] != "repeat"]
    for name, limit, mine in (
        ("car", CAR_LIMIT_S, [r for r in timed if r["team"] is None]),
        ("team", TEAM_LIMIT_S, [r for r in timed if r["team"] is not None]),
    ):
        waits = [w for r in mine for w in r["waits"]]
        if waits:
            p95 = float(np.quantile(waits, 0.95))
            out[f"wait_{name}"] = {
                "advice": len(waits),
                "median_s": round(float(np.median(waits)), 2),
                "p95_s": round(p95, 2),
                "slowest_s": max(waits),
                "computing_median_s": float(np.median([t for r in mine for t in r["took"]])),
                "met": p95 <= limit,
            }
    real = [r for r in rows if r["kind"] == "real time"]
    if real:
        worst, calculated = max(r["behind_s"] for r in real), [len(r["took"]) for r in real]
        # Without calculations there was nothing to fall behind for.
        met = worst <= MAX_BEHIND_S and min(calculated) > 0
        out["behind"] = {
            "runs": len(real),
            "worst_s": worst,
            "calculations": sum(calculated),
            "met": met,
        }
    return out


__all__ = ["in_real_time", "measure", "prepare_case", "repeat", "summarise"]
