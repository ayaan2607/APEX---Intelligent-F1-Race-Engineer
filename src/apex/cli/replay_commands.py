"""``apex replay run``, ``apex recommend show`` and ``apex recommend audit``."""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import uuid
from collections import Counter
from collections.abc import Callable
from functools import partial
from typing import Any

from sqlalchemy import Engine

from apex.core.clock import SystemClock
from apex.core.settings import Settings
from apex.domain.enums import EventMode
from apex.ingestion.runs import code_version
from apex.recommendation import audit as auditing
from apex.recommendation import store
from apex.recommendation.adviser import Adviser, NoAdviceError, load_adviser
from apex.recommendation.alerts import ACT, AlertNotice
from apex.recommendation.desk import IN_FORCE, REPLACED, StatusChange
from apex.recommendation.record import ISSUED, Recommendation
from apex.recommendation.what_if import WhatIf, parse_plan, what_if
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.streaming.advised_replay import AdviceListener, Subject, load_race, team_subject
from apex.streaming.race_replay import RaceReplay

HELP = "commands: pause, resume, speed N, speed max, lap N, what-if 25:hard[,41:soft], quit"


def add_commands(replay: argparse.ArgumentParser, commands: Any) -> None:
    """Add ``replay run`` and the ``recommend`` commands."""
    run_ = replay.add_subparsers(dest="replay", required=False).add_parser(
        "run", help="play a stored race back and give advice along the way"
    )
    run_.add_argument("--event", required=True, help="event id, e.g. 2024-05")
    who = run_.add_mutually_exclusive_group(required=True)
    who.add_argument("--driver", help="advise one car")
    who.add_argument("--team", help="advise both cars of a team")
    run_.add_argument("--from-lap", type=int, default=1, help="first lap with advice")
    run_.add_argument("--to-lap", type=int, default=None, help="last lap with advice")
    run_.add_argument(
        "--speed", type=float, default=None, help="race seconds per second (default: no waiting)"
    )
    run_.add_argument(
        "--interactive", action="store_true", help=f"read commands while playing; {HELP}"
    )
    run_.add_argument(
        "--what-if",
        type=parse_plan,
        default=None,
        metavar="PLAN",
        help="at the first lap with advice, also simulate this plan, e.g. 25:hard (one car only)",
    )
    run_.add_argument("--no-store", action="store_true", help="do not store the advice")

    recommend = commands.add_parser("recommend", help="stored recommendations")
    kinds = recommend.add_subparsers(dest="recommend", required=True)
    for name, text in (
        ("show", "show stored advice in full"),
        ("audit", "check stored advice against later data and what really happened"),
    ):
        parser = kinds.add_parser(name, help=text)
        parser.add_argument("--event", required=True, help="event id, e.g. 2024-05")
        parser.add_argument("--run", type=uuid.UUID, default=None, help="default: the latest run")
        parser.add_argument("--driver", default=None)
        parser.add_argument("--lap", type=int, action="append", default=None)


# Printing ------------------------------------------------------------------


def _line(record: dict[str, Any]) -> str:
    who = "+".join(record["drivers"])
    text = record["action"] or f"no advice: {record['withheld_reason']}"
    return f"lap {record['lap']:>2} {record['moment_utc']:%H:%M:%S} {who}: {text}"


def print_advice(record: Recommendation) -> None:
    """One recommendation as it is issued."""
    plain = {
        "lap": record.lap,
        "moment_utc": record.moment_utc,
        "drivers": record.drivers,
        "action": record.action,
        "withheld_reason": record.withheld_reason,
    }
    print(f"[{record.mode.value}] {_line(plain)}  ({', '.join(record.triggers)})", flush=True)
    for reason in record.reasons if record.status == ISSUED else ():
        print(f"      - {reason}", flush=True)


def print_alert(mode: EventMode, notice: AlertNotice) -> None:
    """An alert as it is raised; its end only when someone was told to act."""
    alert = notice.alert
    if notice.raised:
        print(
            f"[{mode.value}] lap {alert.lap:>2} {notice.at:%H:%M:%S} ALERT"
            f" {alert.urgency.upper()} {alert.text}: {notice.reason}",
            flush=True,
        )
    elif alert.urgency == ACT:
        print(
            f"[{mode.value}] {notice.at:%H:%M:%S} alert over: {alert.text} ({notice.reason})",
            flush=True,
        )


def print_status(mode: EventMode, change: StatusChange) -> None:
    """Advice that is no longer in force; being replaced is the normal end and not shown."""
    if change.status in (IN_FORCE, REPLACED):
        return
    print(
        f"[{mode.value}] {change.at:%H:%M:%S} advice of lap {change.record.lap}"
        f" {change.status.replace('_', ' ')}: {change.reason}",
        flush=True,
    )


def print_what_if(found: WhatIf) -> None:
    """The plan asked about next to the recommended one."""
    print(f"[{found.label}] {found.driver_id} from lap {found.lap}, simulated")
    for name, option in (("asked", found.asked), ("recommended", found.recommended)):
        stops = ", ".join(f"lap {lap} {tyre}" for lap, tyre in option.plan) or "no further stop"
        print(
            f"      {name:<12} {stops:<28} {option.points:5.1f} points, P{option.position:.1f}"
            f" (80 %: P{option.p10:.0f}-P{option.p90:.0f})"
        )
    if found.breaks_rule:
        print("      the plan asked about never uses a second dry compound: disqualification")


def _print_record(record: dict[str, Any]) -> None:
    record["drivers"] = [d for d in (record["driver_1_id"], record["driver_2_id"]) if d]
    print(f"\n[{record['mode']}] {_line(record)}")
    unknown = record["unknown"]

    def part(title: str, value: Any, name: str) -> None:
        if not value:
            print(f"  {title}: unknown ({unknown.get(name, 'no reason stored')})")
        elif isinstance(value, dict):
            print(f"  {title}: " + ", ".join(f"{k} {_short(v)}" for k, v in value.items()))
        else:
            print(f"  {title}:")
            for item in value:
                print(f"    - {item}")

    print(f"  asked because: {', '.join(record['triggers'])}")
    part("race state", {k: v for k, v in record["race_state"].items() if k != "order"}, "")
    part("reasons", record["reasons"], "reasons")
    part("expected benefit", record["benefit"], "benefit")
    part("risk", record["risk"], "risk")
    part("uncertainty", record["uncertainty"], "uncertainty")
    part(
        "alternatives",
        [
            f"{a['action']}: {a['points']:.1f} points, P{a['position']:.1f},"
            f" {a['difference']:+.2f} ± {a['standard_error']:.2f}"
            for a in record["alternatives"]
        ],
        "alternatives",
    )
    part("competitors", [_rival(c) for c in record["competitors"]], "competitors")
    part("would change it", record["change_conditions"], "change_conditions")
    part("assumptions", record["assumptions"], "assumptions")
    part("versions", record["versions"], "versions")
    for found in record["audit"]:
        print(f"  audit {found['created_at']:%Y-%m-%d} {found['check']}: {found['result']}")


def _short(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.2f}"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_short(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_short(v) for v in value) + "]"
    return str(value)


def _rival(rival: dict[str, Any]) -> str:
    facts, ahead = rival["facts"], rival["predictions"]
    gap = facts["gap_to_focus_s"]
    tyre = f"{facts['compound']} {facts['tyre_age']} laps" if facts["compound"] else "tyre unknown"
    return (
        f"{rival['driver_id']} P{facts['position']}"
        + ("" if gap is None else f" {gap:+.1f} s")
        + f", {tyre}, {ahead['stop_within']['5']:.0%} to stop within 5 laps"
        + (" (position estimated)" if rival["position_estimated"] else "")
    )


# Interactive playback --------------------------------------------------------


def handle(command: str, replay: RaceReplay, ask: Callable[[str], None]) -> str:
    """Carry out one typed command; return what to tell the user."""
    name, _, value = command.strip().lower().partition(" ")
    try:
        if name == "pause":
            replay.pause()
        elif name == "resume":
            replay.resume()
        elif name == "speed":
            replay.set_speed(None if value == "max" else float(value))
        elif name == "lap":
            replay.seek_lap(int(value))
        elif name == "what-if":
            ask(value)
        elif name == "quit":
            replay.stop()
        else:
            return HELP
    except (ValueError, LookupError, NoAdviceError) as error:
        return str(error)
    speed = "max" if replay.speed is None else f"{replay.speed:g}x"
    return f"[{replay.mode.value}] {replay.status.value}, lap {replay.lap}, speed {speed}"


def _keyboard() -> queue.SimpleQueue[str]:
    lines: queue.SimpleQueue[str] = queue.SimpleQueue()

    def read() -> None:
        for line in sys.stdin:
            lines.put(line)

    threading.Thread(target=read, daemon=True).start()
    return lines


# Commands --------------------------------------------------------------------


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Play a stored race and store the advice given."""
    if args.team and args.what_if is not None:
        print("--what-if needs --driver", file=sys.stderr)
        return 2
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        return _run(args, settings, engine)
    except LookupError as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        engine.dispose()


def _run(args: argparse.Namespace, settings: Settings, engine: Engine) -> int:
    race = load_race(engine, args.event)
    subject = team_subject(race, args.team) if args.team else Subject((args.driver,))
    if args.driver and args.driver not in race.context.teams:
        raise LookupError(f"{args.driver} did not enter; drivers: {', '.join(race.drivers)}")
    print("loading the registered models", flush=True)
    adviser: Adviser = load_adviser(
        engine, settings.data_dir, args.event, race.context.circuit_id, EventMode.REPLAY
    )
    run_id, version, clock = uuid.uuid4(), code_version(), SystemClock()
    counts: Counter[str] = Counter()
    wanted = [args.what_if] if args.what_if is not None else []

    def ask(plan: tuple[tuple[int, str], ...]) -> None:
        now = replay.now
        if now is None or args.driver is None:
            raise ValueError("what-if needs one car and a race under way")
        print_what_if(what_if(adviser, replay.feed, args.driver, plan, now))

    def on_advice(record: Recommendation) -> None:
        print_advice(record)
        counts[record.status] += 1
        if not args.no_store:
            store.save(engine, run_id, [record], version, clock)
        while wanted:
            try:
                ask(wanted.pop())
            except (ValueError, NoAdviceError) as error:
                print(f"      what-if: {error}", file=sys.stderr)

    last = args.to_lap or adviser.total_laps - 2
    mode = EventMode.REPLAY
    listener = AdviceListener(
        adviser,
        [subject],
        on_advice,
        (args.from_lap, last),
        on_status=partial(print_status, mode),
        on_alert=partial(print_alert, mode),
    )
    replay = RaceReplay(race.events, race.context, race.drivers, listener)
    print(f"[{replay.mode.value}] {args.event}: a past race played back, not live data")
    replay.seek_lap(max(0, args.from_lap - 1))
    lines = _keyboard() if args.interactive else None
    if args.interactive:
        print(HELP)

    def control(current: RaceReplay) -> None:
        if lines is not None:
            while not lines.empty():
                print(handle(lines.get(), current, lambda text: ask(parse_plan(text))), flush=True)
        if subject.watcher.lap > last:
            current.stop()

    adviser.start_helper()
    try:
        replay.play(args.speed, control)
    finally:
        adviser.close()
    print(f"{counts[ISSUED]} recommendations, {counts.total() - counts[ISSUED]} times no advice")
    if not args.no_store:
        print(f"stored as run {run_id}")
    return 0


def _records(
    args: argparse.Namespace, engine: Engine
) -> tuple[uuid.UUID, list[dict[str, Any]]] | None:
    session = f"{args.event}-R"
    run_id = args.run or store.latest_run(engine, session)
    records = store.load_run(engine, run_id, args.driver, args.lap) if run_id else []
    records = [r for r in records if r["session_id"] == session]
    if run_id is None or not records:
        print(f"no stored advice for {session} with these filters", file=sys.stderr)
        return None
    return run_id, records


def show(args: argparse.Namespace, settings: Settings) -> int:
    """Print stored advice in full."""
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        found = _records(args, engine)
        if found is None:
            return 1
        print(f"run {found[0]}")
        for record in found[1]:
            _print_record(record)
    finally:
        engine.dispose()
    return 0


def audit(args: argparse.Namespace, settings: Settings) -> int:
    """Check stored advice and append the findings."""
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        found = _records(args, engine)
        if found is None:
            return 1
        run_id, records = found
        race = load_race(engine, args.event)
        findings = auditing.audit_run(
            engine, settings.data_dir, records, race.events, race.context, race.drivers
        )
        auditing.save_findings(engine, findings, code_version(), SystemClock())
    finally:
        engine.dispose()
    by_record: dict[uuid.UUID, dict[str, str]] = {}
    for finding in findings:
        by_record.setdefault(finding.recommendation_id, {})[finding.check] = finding.result
    print(f"run {run_id}")
    for record in records:
        record["drivers"] = [d for d in (record["driver_1_id"], record["driver_2_id"]) if d]
        results = by_record[record["recommendation_id"]]
        print(f"{_line(record)}  [inputs {results['inputs']}, outcome {results['outcome']}]")
    for check, counts in auditing.summarise(findings).items():
        print(f"{check}: " + ", ".join(f"{n} {result}" for result, n in counts.items()))
    print("a different outcome is not an error: the advised race was never run")
    return 0


__all__ = ["add_commands", "audit", "handle", "print_advice", "print_what_if", "run", "show"]
