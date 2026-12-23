"""``apex live``: follow a session live, simulate one, and check how live mode copes."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select

from apex import __version__
from apex.cli.replay_commands import GHOST_HELP, Printer
from apex.core.clock import SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.core.settings import ConfigurationError, Settings
from apex.domain.enums import EventMode, SessionType
from apex.features.laps import SessionContext
from apex.ingestion.historical_events import RETIREMENT_SESSIONS
from apex.ingestion.live_events import TOPICS
from apex.ingestion.live_setup import LiveTarget, NotLiveError, live_target
from apex.recommendation.advice_eval import Variant, check_targets, run_advice_evaluation
from apex.recommendation.adviser import KEEP_THROUGH
from apex.recommendation.alerts import KINDS, AlertConfig
from apex.recommendation.record import ISSUED
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.openf1.client import OpenF1Client, OpenF1Error
from apex.sources.openf1.live import BearerAuth, LiveAccessError, MqttFeed, TokenProvider
from apex.storage import schema
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.storage.repositories.live_advice import load_alerts, load_statuses
from apex.storage.repositories.run_boards import latest_runs
from apex.strategy.decision_eval import DecisionConfig
from apex.streaming import strategy_eval
from apex.streaming.advised_run import (
    COMPLETED,
    FAILED,
    STOPPED,
    FeedRun,
    RunRequest,
    pace,
    prepare_simulation,
)
from apex.streaming.labels import run_state
from apex.streaming.live_eval import SCENARIOS, evaluate_event, summarise
from apex.streaming.live_recording import Header, read_header
from apex.streaming.live_runner import LiveRunner
from apex.streaming.live_simulation import play_recording
from apex.streaming.workers import Beside, worker_for

USER_AGENT = f"APEX-F1-Research/{__version__}"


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
        parser.add_argument("--ghost", action="append", default=[], help=GHOST_HELP)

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


def _summary(run: FeedRun) -> None:
    session, mode = run.session, run.mode.value
    state, stats = session.feed.state, session.stats
    print(
        f"[{mode}] {stats['messages']} messages, {stats['snapshots']} catch-up answers,"
        f" {len(session.timing.events)} events, leader completed {state.leader_laps} laps"
    )
    open_ = session.health.current
    print(f"[{mode}] data problems at the end: {len(open_) or 'none'}")
    for problem in open_[:10]:
        print(f"      {problem.kind} {problem.subject}: {problem.detail}")
    if len(open_) > 10:
        print(f"      and {len(open_) - 10} more")
    if run.listener is not None:
        issued = run.counts[ISSUED]
        print(
            f"{issued} recommendations, {run.counts.total() - issued} times no advice,"
            f" {run.alerts} alerts"
        )
        wait = run.advice_stats()["advice_wait_s"]
        if wait is not None:
            print(
                f"time from message to advice: median {wait['median']:.1f} s,"
                f" 95 % {wait['p95']:.1f} s, slowest {wait['slowest']:.1f} s"
            )
    if run.request.store:
        print(f"stored as run {run.run_id}")
    if run.recorder is not None:
        print(f"recorded in {run.recorder.path}")


# One run --------------------------------------------------------------------------


def _request(args: argparse.Namespace, event_id: str, **more: Any) -> RunRequest:
    if args.driver or args.team:
        print("loading the registered models", flush=True)
    return RunRequest(
        event_id,
        driver_id=args.driver,
        team_id=args.team,
        from_lap=args.from_lap,
        to_lap=args.to_lap,
        store=not args.no_store,
        ghosts=tuple(args.ghost),
        **more,
    )


@contextmanager
def _finished(run: FeedRun) -> Iterator[None]:
    """Store how the run ended, and say how it went."""
    ended, why = COMPLETED, None
    try:
        yield
    except KeyboardInterrupt:
        ended = STOPPED
        print("stopped")
    except BaseException as error:
        ended, why = FAILED, f"{type(error).__name__}: {error}"
        raise
    finally:
        run.close(ended, why)
        _summary(run)


def _simulate(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    clock = SystemClock()
    if args.recording is not None:
        header = read_header(args.recording)
        target = load_context(header)
        event_id = header.session_id.rpartition("-")[0]
        run = FeedRun(
            engine,
            settings,
            _request(args, event_id, speed=args.speed, delay_s=args.delay),
            EventMode.REPLAY,
            target,
            clock,
            worker_for(args.speed, args.delay),
            Printer(),
            record=False,
        )
        print(f"[replay] {header.session_id}: recording of a {header.mode} run, not live data")
        wait = pace(args.speed)

        def step(at: datetime) -> None:
            run.step()
            wait(at)

        with _finished(run):
            play_recording(run.session, args.recording, step)
        return 0
    request = _request(
        args,
        args.event,
        speed=args.speed,
        delay_s=args.delay,
        fault=args.fault,
        seed=args.seed,
    )
    simulation = prepare_simulation(engine, settings, request, clock, Printer())
    print(f"[simulated] {args.event}: a stored race sent as if it were live ({args.fault})")
    with _finished(simulation.run):
        simulation.play()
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
        # Only this connection may be called live; see `mode_of`.
        request = _request(args, args.event)
        run = FeedRun(
            engine, settings, request, EventMode.LIVE, target, clock, Beside(), Printer()
        )

        def fetch(topic: str) -> list[dict[str, Any]]:
            return client.records(topic, session_key=target.session_key).items

        def every_second() -> None:
            run.behind_s = runner.behind_s
            run.step()

        runner = LiveRunner(run.session, fetch, clock, every_second)
        topics = tuple(
            t for t in TOPICS if t != "session_result" or session_type in RETIREMENT_SESSIONS
        )
        with _finished(run):
            feed = MqttFeed(topics, runner.on_record, runner.on_link, clock, token)
            if feed.mode is not EventMode.LIVE:
                raise LiveAccessError("this is not OpenF1's encrypted live feed")
            print(f"[live] {target.context.session_id}: following OpenF1; stop with Ctrl+C")
            runner.run(feed)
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
        state: str = run_state(run, now)
        if run["finished_at"] is not None:
            state += f" {run['finished_at']:%Y-%m-%d %H:%M}"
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
