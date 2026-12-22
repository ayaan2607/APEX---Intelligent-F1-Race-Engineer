"""``apex ghost``: what would have happened had a car stopped differently (Milestone 30)."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any

from apex.core.clock import SystemClock
from apex.core.settings import Settings
from apex.ghost.desk import GhostDesk
from apex.ghost.scenario import (
    DEFAULT_ITERATIONS,
    DEFAULT_SEED,
    HINDSIGHT,
    WORLDS,
    Scenario,
    parse_plan,
)
from apex.ingestion.runs import code_version
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.storage.repositories import ghosts


def add_commands(commands: Any) -> None:
    """Add the ``ghost`` command group."""
    ghost = commands.add_parser(
        "ghost", help="simulate another pit plan for one car from a moment of a stored race"
    )
    kinds = ghost.add_subparsers(dest="ghost_command", required=True)
    branch = kinds.add_parser("branch", help="the cars at the end of a lap, to choose from")
    branch.add_argument("--event", required=True, help="event id, e.g. 2024-01")
    branch.add_argument("--lap", type=int, required=True, help="the end of this lap")
    create = kinds.add_parser("create", help="store a ghost (and calculate it with --calculate)")
    create.add_argument("--event", required=True)
    create.add_argument("--lap", type=int, required=True)
    create.add_argument("--driver", required=True)
    create.add_argument(
        "--plan", required=True, help="stops after the lap, e.g. 25:hard,41:soft; none stays out"
    )
    create.add_argument("--world", choices=WORLDS, default=HINDSIGHT)
    create.add_argument("--iterations", type=int, default=DEFAULT_ITERATIONS)
    create.add_argument("--seed", type=int, default=DEFAULT_SEED)
    create.add_argument("--name", default="")
    create.add_argument("--calculate", action="store_true")
    for name, text in (
        ("calculate", "simulate a stored ghost again and store the result"),
        ("show", "a stored ghost and its latest result"),
    ):
        parser = kinds.add_parser(name, help=text)
        parser.add_argument("scenario_id", type=uuid.UUID)
        if name == "show":
            parser.add_argument("--json", action="store_true", help="the whole result as JSON")
    listing = kinds.add_parser("list", help="stored ghosts, newest first")
    listing.add_argument("--event", default=None)
    revise = kinds.add_parser("revise", help="a new ghost from a stored one, with changes")
    revise.add_argument("scenario_id", type=uuid.UUID)
    revise.add_argument("--plan")
    revise.add_argument("--world", choices=WORLDS)
    revise.add_argument("--iterations", type=int)
    revise.add_argument("--seed", type=int)
    revise.add_argument("--lap", type=int)
    revise.add_argument("--name")
    copy = kinds.add_parser("copy", help="a copy of a stored ghost under another name")
    copy.add_argument("scenario_id", type=uuid.UUID)
    copy.add_argument("--name", default="")


def _desk(settings: Settings) -> GhostDesk:
    engine = create_engine_from_settings(settings)
    assert_schema_current(engine)
    clock = SystemClock()
    return GhostDesk(engine, settings.data_dir, clock.now, code_version())


def _print_result(row: dict[str, Any]) -> None:
    result = row["result"]
    branch, eff = result["branch"], result["effect"]
    real = result["reality"]
    print(
        f"{branch['event_id']} {branch['driver_id']}: from the end of lap {branch['lap']} "
        f"(P{branch['position']}, {branch['compound']} {branch['tyre_age']:.0f} laps old); "
        f"world: {result['world']}; {result['iterations']} simulated races, seed {result['seed']}"
    )
    print(f"  REALITY (historical): plan {real['plan']}, finished {real['finish_position']}")
    for name in ("baseline", "ghost"):
        line = result["timelines"][name]
        done = line["finish"]
        print(
            f"  {name.upper()} (hypothetical): plan {line['plan']}: position "
            f"{done['position_mean']:.2f} (10-90 %: {done['position']['p10']:.0f} to "
            f"{done['position']['p90']:.0f}), points {done['points_mean']:.2f}"
        )
    places, points = eff["places_gained"], eff["points_gained"]
    print(
        f"  ghost against baseline: {places['mean']:+.2f} places gained "
        f"(90 %: {places['low']:+.2f} to {places['high']:+.2f}), {points['mean']:+.2f} points; "
        f"ahead in "
        f"{eff['p_ghost_ahead']:.0%}, same place {eff['p_same']:.0%}, behind "
        f"{eff['p_ghost_behind']:.0%} of the simulated races"
    )
    gained = eff.get("time_gained_s")
    if gained:
        print(f"  time gained at the flag: {gained['mean']:+.1f} s")
    fit = result["baseline_against_reality"]
    if fit.get("laps_compared"):
        print(
            f"  baseline against reality: {fit['position_error_mean']:.2f} places off on "
            f"average, real place inside the 10-90 % range on {fit['inside_10_90']:.0%} of laps"
        )
    for title in ("warnings", "notes", "assumptions"):
        for text in result[title]:
            print(f"  {title[:-1]}: {text}")
    print(f"  calculated in {row['seconds']:.1f} s; result {row['ghost_result_id']}")


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Run one ``ghost`` command."""
    try:
        return _run(args, settings)
    except KeyError:
        raise  # a fault in APEX, not a missing race or car
    except (ValueError, LookupError) as error:
        print(f"ghost: {error}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace, settings: Settings) -> int:
    command = args.ghost_command
    desk = _desk(settings)
    if command == "branch":
        found = desk.branch(args.event, args.lap)
        print(f"{found['event_id']}, end of lap {found['lap']} of {found['total_laps']}")
        for car in found["cars"]:
            gap = (
                ""
                if car["gap_ahead_s"] is None
                else f"{car['gap_ahead_s']:5.1f} s behind P{car['position'] - 1}"
            )
            print(
                f"  P{car['position']:<2} {car['driver_id']:<18} {car['compound']:<7} "
                f"{car['tyre_age']:4.0f} laps, {car['stops']} stop(s) {gap:>14}  "
                f"real plan after this lap: {car['real_plan']}"
            )
        for note in found["notes"]:
            print(f"  note: {note}")
        return 0
    if command == "create":
        scenario = Scenario(
            args.event,
            args.lap,
            args.driver,
            parse_plan(args.plan),
            args.world,
            args.iterations,
            args.seed,
            args.name,
        )
        stored = desk.create(scenario)
        print(f"stored ghost {stored['ghost_scenario_id']}: {stored['name']}")
        for warning in stored["warnings"]:
            print(f"  warning: {warning}")
        if args.calculate:
            _print_result(desk.calculate(stored["ghost_scenario_id"]))
        return 0
    if command == "calculate":
        _print_result(desk.calculate(args.scenario_id))
        return 0
    if command == "show":
        stored = desk.stored(args.scenario_id)
        latest = ghosts.latest_result(desk.engine, args.scenario_id)
        if args.json:
            print(json.dumps({"scenario": stored, "result": latest}, indent=1, default=str))
            return 0
        print(f"ghost {stored['ghost_scenario_id']}: {stored['name']}")
        if latest is None:
            print("  not calculated yet: apex ghost calculate <id>")
        else:
            _print_result(latest)
        return 0
    if command == "list":
        session = None if args.event is None else f"{args.event}-R"
        for row in ghosts.scenarios(desk.engine, session):
            when = row["calculated_at"]
            state = "not calculated" if when is None else f"calculated {when:%Y-%m-%d %H:%M} UTC"
            print(f"{row['ghost_scenario_id']}  {row['session_id']}  {row['name']}  ({state})")
        return 0
    if command in ("revise", "copy"):
        if command == "copy":
            stored = desk.duplicate(args.scenario_id, args.name)
        else:
            changes: dict[str, Any] = {
                key: value
                for key, value in (
                    ("plan", None if args.plan is None else parse_plan(args.plan)),
                    ("world", args.world),
                    ("iterations", args.iterations),
                    ("seed", args.seed),
                    ("lap", args.lap),
                    ("name", args.name),
                )
                if value is not None
            }
            stored = desk.revise(args.scenario_id, **changes)
        print(f"stored ghost {stored['ghost_scenario_id']}: {stored['name']}")
        print(f"  from {args.scenario_id}, which is unchanged")
        for warning in stored["warnings"]:
            print(f"  warning: {warning}")
        return 0
    raise AssertionError(f"unknown ghost command {command}")  # pragma: no cover


__all__ = ["add_commands", "run"]
