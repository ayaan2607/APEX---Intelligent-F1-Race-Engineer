"""``apex live``: follow a session live, simulate one, and check how live mode copes."""

from __future__ import annotations

import argparse
import json
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select

from apex import __version__
from apex.cli.replay_commands import print_advice, print_alert, print_status
from apex.core.clock import Clock, SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.core.settings import ConfigurationError, Settings
from apex.domain.enums import EventMode, SessionType
from apex.features.feed import LiveFeed
from apex.features.laps import SessionContext
from apex.ingestion.historical_events import RETIREMENT_SESSIONS
from apex.ingestion.live_events import TOPICS, EventChanges, LiveTiming
from apex.ingestion.live_setup import LiveTarget, NotLiveError, live_target, stored_target
from apex.ingestion.runs import code_version
from apex.racestate.state import state_hash
from apex.recommendation import store as advice_store
from apex.recommendation.advice_eval import Variant, check_targets, run_advice_evaluation
from apex.recommendation.adviser import KEEP_THROUGH, load_adviser
from apex.recommendation.alerts import KINDS, AlertConfig, AlertNotice
from apex.recommendation.desk import StatusChange
from apex.recommendation.record import ISSUED, Recommendation
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.openf1.client import OpenF1Client, OpenF1Error
from apex.sources.openf1.live import BearerAuth, LiveAccessError, MqttFeed, TokenProvider
from apex.storage import schema
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.storage.repositories.event_log import events_sha256
from apex.storage.repositories.live_advice import ChangeWriter, load_alerts, load_statuses
from apex.storage.repositories.live_runs import EventWriter, latest_runs, start_run, update_run
from apex.strategy.decision_eval import DecisionConfig
from apex.streaming import strategy_eval
from apex.streaming.advised_replay import AdviceListener, Subject, load_race
from apex.streaming.live_eval import SCENARIOS, evaluate_event, faults_of, summarise
from apex.streaming.live_health import LoggedProblem
from apex.streaming.live_recording import Header, Recorder, read_header
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_session import LiveSession
from apex.streaming.live_simulation import play_recording, simulate
from apex.streaming.live_simulator import SimulatedOpenF1, stored_records, without
from apex.streaming.workers import Beside, Worker, worker_for

USER_AGENT = f"APEX-F1-Research/{__version__}"
SAVE_EVERY = timedelta(seconds=10)
LOST_AFTER = timedelta(minutes=1)


_BEHAVIOUR: dict[str, Callable[[Engine, Path, str, bool], dict[str, Any]]] = {
    "repeat": strategy_eval.repeat,
    "measure": strategy_eval.measure,
    "real-time": strategy_eval.in_real_time,
}


def add_commands(commands: Any) -> None:
    """Add the ``live`` commands."""
    live = commands.add_parser("live", help="follow a session live, or simulate one")
    kinds = live.add_subparsers(dest="live", required=True)

    run_ = kinds.add_parser("run", help="follow a session live (paid OpenF1 access)")
    run_.add_argument("--event", required=True, help="event id, e.g. 2027-01")
    run_.add_argument("--session", default="R", help="session type (default: R)")

    sim = kinds.add_parser("simulate", help="send a stored race through live mode")
    source = sim.add_mutually_exclusive_group(required=True)
    source.add_argument("--event", help="event id, e.g. 2024-05")
    source.add_argument("--recording", type=Path, help="play a recorded live run back")
    sim.add_argument("--fault", choices=SCENARIOS, default="clean", help="what goes wrong")
    sim.add_argument("--seed", type=int, default=1, help="seed of the random faults")
    sim.add_argument(
        "--speed", type=float, default=None, help="race seconds per second (default: no waiting)"
    )

    sim.add_argument(
        "--delay",
        type=float,
        default=4.0,
        help="race seconds a calculation takes when not waiting (default: 4, the same every"
        " time); with --speed it takes as long as it takes",
    )

    for parser in (run_, sim):
        who = parser.add_mutually_exclusive_group()
        who.add_argument("--driver", help="advise one car")
        who.add_argument("--team", help="advise both cars of a team")
        parser.add_argument("--from-lap", type=int, default=1, help="first lap with advice")
        parser.add_argument("--to-lap", type=int, default=None, help="last lap with advice")
        parser.add_argument("--no-store", action="store_true", help="store nothing")

    status_ = kinds.add_parser("status", help="show the latest live runs and their data quality")
    status_.add_argument("--event", default=None)
    status_.add_argument("--runs", type=int, default=5)

    alerts = kinds.add_parser("alerts", help="show the alerts and advice of a live run")
    alerts.add_argument("--event", default=None, help="the latest run of this event")
    alerts.add_argument("--run", type=uuid.UUID, default=None, help="this run")
    alerts.add_argument("--kind", choices=KINDS, action="append", default=None)
    alerts.add_argument("--driver", default=None)

    check = kinds.add_parser("evaluate", help="test live mode on stored races with faults")
    check.add_argument("--seasons", type=int, nargs="+", required=True)
    check.add_argument("--events", nargs="+", default=None, help="only these events")
    check.add_argument("--workers", type=int, default=1)
    check.add_argument("--output", type=Path, default=None, help="report (JSON)")

    quality = kinds.add_parser(
        "evaluate-advice", help="steadiness, delay and undercut alerts on seasons not trained on"
    )
    quality.add_argument("--train-seasons", type=int, nargs="+", required=True)
    quality.add_argument("--test-seasons", type=int, nargs="+", required=True)
    quality.add_argument("--events", nargs="+", default=None, help="only these events")
    quality.add_argument("--workers", type=int, default=1)
    quality.add_argument("--output", type=Path, default=None, help="report (JSON) and tables")

    behaviour = kinds.add_parser(
        "evaluate-timing", help="repeatability, alerts and time to advice on the simulated feed"
    )
    behaviour.add_argument("--kind", choices=tuple(_BEHAVIOUR), required=True)
    behaviour.add_argument("--events", nargs="+", required=True)
    behaviour.add_argument("--team", action="store_true", help="advise both cars of a team")
    behaviour.add_argument("--workers", type=int, default=1, help="only for --kind repeat")
    behaviour.add_argument("--output", type=Path, default=None, help="report (JSON)")


# Printing ------------------------------------------------------------------------


def _print_problem(mode: EventMode) -> Callable[[LoggedProblem], None]:
    def show(entry: LoggedProblem) -> None:
        problem = entry.problem
        at = entry.until or entry.since
        word = "solved" if entry.until else "problem"
        text = f"{word}: {problem.kind} {problem.subject}: {problem.detail}"
        print(f"[{mode.value}] {at:%H:%M:%S} data {text}", flush=True)

    return show


def _summary(session: LiveSession, mode: EventMode) -> None:
    state = session.feed.state
    stats = session.stats
    print(
        f"[{mode.value}] {stats['messages']} messages, {stats['snapshots']} catch-up answers,"
        f" {len(session.timing.events)} events, leader completed {state.leader_laps} laps"
    )
    open_ = session.health.current
    print(f"[{mode.value}] data problems at the end: {len(open_) or 'none'}")
    for problem in open_[:10]:
        print(f"      {problem.kind} {problem.subject}: {problem.detail}")
    if len(open_) > 10:
        print(f"      and {len(open_) - 10} more")


# One run --------------------------------------------------------------------------


class _Run:
    """A live session with its recording, storage and advice."""

    def __init__(
        self,
        args: argparse.Namespace,
        settings: Settings,
        engine: Engine,
        target: LiveTarget,
        mode: EventMode,
        faults: str | None,
        clock: Clock,
        record: bool,
        worker: Worker,
    ) -> None:
        self.run_id, self.mode, self.clock = uuid.uuid4(), mode, clock
        self._engine, self._store = engine, not args.no_store
        self._saved: datetime | None = None
        self.counts: Counter[str] = Counter()
        self.alerts = 0
        self._version = code_version()
        started = clock.now()
        session_id = target.context.session_id
        self.recorder: Recorder | None = None
        if record and self._store:
            name = f"{started:%Y%m%dT%H%M%S}-{mode.value}-{str(self.run_id)[:8]}.jsonl.gz"
            self.recorder = Recorder(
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
                    code_version=self._version,
                    faults=faults,
                ),
            )
        if self._store:
            start_run(
                engine,
                {
                    "run_id": self.run_id,
                    "session_id": session_id,
                    "mode": mode.value,
                    "provider_session_key": target.session_key,
                    "faults": faults,
                    "recording": self._recording(settings),
                    "started_at": started,
                    "code_version": self._version,
                },
            )
        self._writer = EventWriter(engine, self.run_id)
        self._changes = ChangeWriter(engine, self.run_id)
        self.behind_s: float | None = None
        self.listener = self._listener(args, settings, target, worker)
        timing = LiveTiming(
            session_id,
            target.session_key,
            SessionType(target.context.session_type),
            target.numbers,
            target.start,
            mode,
        )
        self.session = LiveSession(
            timing,
            LiveFeed(target.context, sorted(target.context.teams)),
            listener=self.listener,
            record=self.recorder,
            on_problem=_print_problem(mode),
            on_events=self._keep if self._store else None,
        )
        if self.listener is not None:
            self.listener.gate = self.session.why_no_advice

    def _recording(self, settings: Settings) -> str | None:
        if self.recorder is None:
            return None
        return self.recorder.path.relative_to(settings.data_dir).as_posix()

    def _listener(
        self, args: argparse.Namespace, settings: Settings, target: LiveTarget, worker: Worker
    ) -> AdviceListener | None:
        if not args.driver and not args.team:
            return None
        teams = target.context.teams
        if args.team:
            cars = sorted(d for d, t in teams.items() if t == args.team)
            if len(cars) != 2:
                raise LookupError(f"{args.team} entered {len(cars)} car(s)")
            subject = Subject((cars[0], cars[1]), args.team)
        elif args.driver in teams:
            subject = Subject((args.driver,))
        else:
            raise LookupError(f"{args.driver} did not enter; drivers: {', '.join(sorted(teams))}")
        print("loading the registered models", flush=True)
        event_id = target.context.session_id.rsplit("-", 1)[0]
        adviser = load_adviser(
            self._engine, settings.data_dir, event_id, target.context.circuit_id, self.mode
        )
        adviser.start_helper()
        last = args.to_lap or adviser.total_laps - 2
        listener = AdviceListener(
            adviser,
            [subject],
            self._advice,
            (args.from_lap, last),
            worker,
            self._status,
            self._alert,
        )
        listener.forgiving = self.mode is EventMode.LIVE
        return listener

    def _advice(self, record: Recommendation) -> None:
        print_advice(record)
        self.counts[record.status] += 1
        if self._store:
            advice_store.save(self._engine, self.run_id, [record], self._version, self.clock)

    def _status(self, change: StatusChange) -> None:
        print_status(self.mode, change)
        if self._store:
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
        print_alert(self.mode, notice)
        self.alerts += notice.raised
        if self._store:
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

    def _keep(self, changes: EventChanges, at: datetime) -> None:
        self._writer.add(changes.changed, changes.withdrawn, at)

    def save(self, final: bool = False) -> None:
        """Store what is new, at most every ten seconds."""
        now = self.clock.now()
        if not self._store or (
            not final and self._saved is not None and now - self._saved < SAVE_EVERY
        ):
            return
        self._saved = now
        self._writer.flush()
        self._changes.flush()
        session = self.session
        values: dict[str, Any] = {
            "stats": {
                **session.stats,
                **{f"records_{k}": v for k, v in session.timing.counts().items()},
                "records_ignored": dict(session.timing.stats),
                "last_message_utc": session.last_message and session.last_message.isoformat(),
                "saved_at": now.isoformat(),
                **self._advice_stats(),
            },
            "problems": [
                {
                    "kind": e.problem.kind,
                    "subject": e.problem.subject,
                    "detail": e.problem.detail,
                    "since": e.since.isoformat(),
                    "until": e.until and e.until.isoformat(),
                }
                for e in session.health.entries
            ],
        }
        if final:
            values["finished_at"] = now
            values["final_state_hash"] = state_hash(session.feed.state)
            values["events_sha256"] = events_sha256(session.timing.events)
        update_run(self._engine, self.run_id, values)

    def _advice_stats(self) -> dict[str, Any]:
        """How long advice took, and how long the slowest message waited."""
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
            "message_behind_s": self.behind_s,
        }

    def close(self) -> None:
        """Finish recording, storage and the models' helper."""
        if self.listener is not None:
            if self.session.now is not None:
                self.listener.finish(self.session.now)
            self.listener.adviser.close()
        if self.recorder is not None:
            self.recorder.__exit__()
        self.save(final=True)
        _summary(self.session, self.mode)
        if self.listener is not None:
            issued = self.counts[ISSUED]
            print(
                f"{issued} recommendations, {self.counts.total() - issued} times no advice,"
                f" {self.alerts} alerts"
            )
            wait = self._advice_stats().get("advice_wait_s")
            if wait is not None:
                print(
                    f"time from message to advice: median {wait['median']:.1f} s,"
                    f" 95 % {wait['p95']:.1f} s, slowest {wait['slowest']:.1f} s"
                )
        if self._store:
            print(f"stored as run {self.run_id}")
        if self.recorder is not None:
            print(f"recorded in {self.recorder.path}")


def _pace(speed: float | None) -> Callable[[datetime], None] | None:
    if speed is None:
        return None
    if speed <= 0:
        raise ValueError("--speed must be positive")
    begun: list[tuple[datetime, float]] = []

    def wait(at: datetime) -> None:
        if not begun:
            begun.append((at, time.monotonic()))
        race_s = (at - begun[0][0]).total_seconds()
        left = begun[0][1] + race_s / speed - time.monotonic()
        if left > 0:
            time.sleep(left)

    return wait


def _simulate(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    clock = SystemClock()
    pace, worker = _pace(args.speed), worker_for(args.speed, args.delay)
    if args.recording is not None:
        header = read_header(args.recording)
        race = load_context(header)
        run = _Run(args, settings, engine, race, EventMode.REPLAY, None, clock, False, worker)
        print(f"[replay] {header.session_id}: recording of a {header.mode} run, not live data")
        try:
            play_recording(run.session, args.recording, pace)
        finally:
            run.close()
        return 0
    stored = load_race(engine, args.event)
    records = stored_records(engine, settings.data_dir, stored.context.session_id)
    whole = SimulatedOpenF1(records)
    faults = faults_of(args.fault, args.seed, (whole.end - whole.begin).total_seconds())
    server = SimulatedOpenF1(without(records, faults))
    target = stored_target(engine, stored.context, server.session_key)
    named = None if args.fault == "clean" else f"{args.fault}, seed {args.seed}"
    run = _Run(args, settings, engine, target, EventMode.SIMULATED, named, clock, True, worker)
    print(f"[simulated] {args.event}: a stored race sent as if it were live ({args.fault})")
    try:
        simulate(run.session, server, faults, pace)
    finally:
        run.close()
    return 0


def load_context(header: Header) -> LiveTarget:
    """What a recording says about its session."""
    event_id, _, session_type = header.session_id.rpartition("-")
    return LiveTarget(
        session_key=header.session_key,
        context=SessionContext(
            header.session_id, int(event_id[:4]), header.circuit_id, session_type, header.teams
        ),
        numbers=header.drivers,
        start=header.scheduled_start,
        end=None,
    )


def _live(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    if settings.openf1_username is None or settings.openf1_password is None:
        raise ConfigurationError(
            "live data needs a paid OpenF1 account: set APEX_OPENF1_USERNAME and"
            " APEX_OPENF1_PASSWORD in .env. Without one, use `apex live simulate`"
        )
    if not settings.openf1_username.get_secret_value():
        raise ConfigurationError("APEX_OPENF1_USERNAME is empty in .env")
    session_type = SessionType(args.session)
    if (args.driver or args.team) and session_type is not SessionType.R:
        raise ValueError("advice is for races only")
    clock = SystemClock()
    token = TokenProvider(settings.openf1_username, settings.openf1_password, clock)
    http = PoliteHttpClient(
        base_url=settings.openf1_base_url,
        user_agent=USER_AGENT,
        limiter=RateLimiter(
            [
                RateLimit(settings.openf1_requests_per_second, timedelta(seconds=1)),
                RateLimit(settings.openf1_requests_per_minute, timedelta(minutes=1)),
            ],
            clock,
            system_sleep,
        ),
        clock=clock,
        auth=BearerAuth(token),
    )
    client = OpenF1Client(
        lambda path, params: http.get(path, params, accept_status=frozenset({404}))
    )
    try:
        target = live_target(engine, client, args.event, session_type, clock.now())
        for note in target.notes:
            print(f"entry: {note}", file=sys.stderr)
        run = _Run(args, settings, engine, target, EventMode.LIVE, None, clock, True, Beside())

        def fetch(topic: str) -> list[dict[str, Any]]:
            return client.records(topic, session_key=target.session_key).items

        def every_second() -> None:
            run.behind_s = runner.behind_s
            run.save()

        runner = LiveRunner(run.session, fetch, clock, every_second)
        topics = tuple(
            t for t in TOPICS if t != "session_result" or session_type in RETIREMENT_SESSIONS
        )
        feed = MqttFeed(topics, runner.on_record, runner.on_link, clock, token)
        assert feed.mode is run.mode
        print(f"[live] {target.context.session_id}: following OpenF1; stop with Ctrl+C")
        try:
            runner.run(feed)
        except KeyboardInterrupt:
            print("stopped")
        finally:
            run.close()
    finally:
        http.close()
    return 0


# Status and evaluation --------------------------------------------------------------


def _status(args: argparse.Namespace, engine: Engine) -> int:
    session = f"{args.event}-R" if args.event else None
    runs = latest_runs(engine, args.runs, session)
    if not runs:
        print("no live runs stored")
        return 0
    now = datetime.now(UTC)
    for run in runs:
        stats, problems = run["stats"], run["problems"]
        saved = stats.get("saved_at")
        if run["finished_at"] is not None:
            state = f"finished {run['finished_at']:%Y-%m-%d %H:%M}"
        elif saved and now - datetime.fromisoformat(saved) < LOST_AFTER:
            state = "running"
        else:
            state = "ended without finishing"
        print(f"[{run['mode']}] {run['session_id']} {state}, run {run['run_id']}")
        if run["faults"]:
            print(f"      simulated faults: {run['faults']}")
        print(
            f"      {stats.get('messages', 0)} messages, last {stats.get('last_message_utc')},"
            f" {stats.get('connection_losses', 0)} connection losses,"
            f" {stats.get('failed_requests', 0)} failed requests"
        )
        still = [p for p in problems if p["until"] is None]
        print(f"      data problems: {len(problems)} in all, {len(still)} at the end")
        for problem in still[:5]:
            print(f"        {problem['kind']} {problem['subject']}: {problem['detail']}")
    return 0


def _alerts(args: argparse.Namespace, engine: Engine) -> int:
    session = f"{args.event}-R" if args.event else None
    runs = latest_runs(engine, 1 if args.run is None else 10_000, session)
    run = next((r for r in runs if args.run in (None, r["run_id"])), None)
    if run is None:
        print("no such live run stored", file=sys.stderr)
        return 1
    label = f"[{run['mode']}]"
    print(f"{label} {run['session_id']}, run {run['run_id']}")
    found = load_alerts(engine, run["run_id"], args.kind, args.driver)
    for alert in found:
        end = "open at the end"
        if alert["ended_at"] is not None:
            end = f"until {alert['ended_at']:%H:%M:%S} ({alert['end_reason']})"
        print(
            f"{label} {alert['at']:%H:%M:%S} lap {alert['lap']:>2} {alert['urgency']:<5}"
            f" {alert['basis']:<10} {alert['text']}: {alert['reason']}; {end}"
        )
    statuses = load_statuses(engine, run["run_id"])
    by_advice: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for status in statuses:
        by_advice.setdefault(status["recommendation_id"], []).append(status)
    if args.kind is None:
        print("advice in force:")
        for changes in by_advice.values():
            first, last = changes[0], changes[-1]
            who = "+".join(d for d in (first["driver_1_id"], first["driver_2_id"]) if d)
            if args.driver is not None and args.driver not in who.split("+"):
                continue
            wait = (first["at"] - first["asked_at"]).total_seconds()
            print(
                f"      lap {first['lap']:>2} {who}: {first['action']}; from"
                f" {first['at']:%H:%M:%S} ({wait:.1f} s after the message), {last['status']}"
                f" {last['at']:%H:%M:%S}: {last['reason']}"
            )
    print(f"{len(found)} alerts, {len(by_advice)} recommendations in force at some time")
    return 0


def _evaluate_one(task: tuple[Settings, str]) -> list[dict[str, Any]]:
    settings, event_id = task
    engine = create_engine_from_settings(settings)
    try:
        return evaluate_event(engine, settings.data_dir, event_id)
    finally:
        engine.dispose()


def _evaluate(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    log, session = schema.event_log_session, schema.session
    query = (
        select(session.c.event_id)
        .join(log, log.c.session_id == session.c.session_id)
        .where(session.c.session_type == "R")
        .order_by(session.c.event_id)
    )
    with engine.connect() as connection:
        stored = [str(row.event_id) for row in connection.execute(query)]
    events = [e for e in stored if int(e[:4]) in args.seasons]
    if args.events:
        events = [e for e in events if e in args.events]
    if not events:
        print("no stored races match", file=sys.stderr)
        return 1
    print(f"testing live mode on {len(events)} stored races: SIMULATED")
    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(args.workers) as pool:
        for found in pool.map(_evaluate_one, [(settings, e) for e in events]):
            rows.extend(found)
    summary = summarise(rows)
    for name, r in summary.items():
        print(
            f"{name:<8} {r['races']} races: same state {r['same_state']}, same lap table"
            f" {r['same_table']}, made up {r['events_made_up']}, removed at the source"
            f" {r['records_removed']} (not reported {r['removed_not_reported']}),"
            f" slowest race p99 {r['p99_s'] * 1000:.0f} ms, worst {r['worst_s'] * 1000:.0f} ms"
        )
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        report = {"label": "SIMULATED", "seasons": args.seasons, "summary": summary, "rows": rows}
        args.output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"report written to {args.output}")
    return 0


def _write(path: Path | None, report: dict[str, Any]) -> None:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"report written to {path}")


def _print_targets(targets: dict[str, dict[str, Any]]) -> None:
    for name, target in targets.items():
        print(f"  {'met   ' if target['met'] else 'MISSED'} {name}: {target}")


def _evaluate_advice(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    config = DecisionConfig(
        train_seasons=tuple(args.train_seasons),
        test_seasons=tuple(args.test_seasons),
        workers=args.workers,
        events=tuple(args.events) if args.events else None,
    )
    own, alerts = config.optimiser, AlertConfig()
    chosen = Variant(own.keep_margin, own.keep_z, KEEP_THROUGH)
    report, tables = run_advice_evaluation(engine, settings.data_dir, config, (chosen,), alerts)
    report["targets"] = check_targets(report["advice"], report["undercut_alerts"], chosen.name)
    print(report["label"])
    print(json.dumps({k: report[k] for k in ("advice", "undercut_alerts")}, indent=1))
    _print_targets(report["targets"])
    _write(args.output, report)
    if args.output is not None:
        for name, table in tables.items():
            table.write_parquet(args.output.with_name(f"{args.output.stem}_{name}.parquet"))
    return 0


def _behaviour_of(task: tuple[Settings, str, str, bool]) -> dict[str, Any]:
    settings, kind, event_id, team = task
    engine = create_engine_from_settings(settings)
    try:
        return _BEHAVIOUR[kind](engine, settings.data_dir, event_id, team)
    finally:
        engine.dispose()


def _evaluate_timing(args: argparse.Namespace, settings: Settings) -> int:
    if args.workers > 1 and args.kind != "repeat":
        raise ValueError("times are only true when one race runs alone: use one worker")
    tasks = [(settings, args.kind, e, args.team) for e in args.events]
    rows = []
    with ProcessPoolExecutor(args.workers) as pool:
        for row in pool.map(_behaviour_of, tasks):
            print(
                f"{row['event_id']}: {row['issued']} advised, {row['alerts']} alerts", flush=True
            )
            rows.append(row)
    summary = strategy_eval.summarise(rows)
    print("SIMULATED")
    _print_targets(summary)
    _write(args.output, {"label": "SIMULATED", "summary": summary, "rows": rows})
    return 0


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Run a ``live`` command."""
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        if args.live == "run":
            return _live(args, settings, engine)
        if args.live == "simulate":
            return _simulate(args, settings, engine)
        if args.live == "status":
            return _status(args, engine)
        if args.live == "alerts":
            return _alerts(args, engine)
        if args.live == "evaluate-advice":
            return _evaluate_advice(args, settings, engine)
        if args.live == "evaluate-timing":
            return _evaluate_timing(args, settings)
        return _evaluate(args, settings, engine)
    except (
        ConfigurationError,
        HttpFetchError,
        LiveAccessError,
        LookupError,
        NotLiveError,
        OpenF1Error,
        ValueError,
    ) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        engine.dispose()


__all__ = ["add_commands", "run"]
