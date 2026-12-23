"""``apex ghost``: what would have happened had a car stopped differently (Milestones 30-31)."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError

from apex.core.clock import SystemClock
from apex.core.settings import Settings
from apex.ghost.compare import MAX_COMPARED
from apex.ghost.desk import GhostDesk
from apex.ghost.follower import plan_from
from apex.ghost.scenario import (
    DEFAULT_ITERATIONS,
    DEFAULT_SEED,
    HINDSIGHT,
    MAX_RIVAL_LAPS,
    OVERCUT,
    REAL_PLAN,
    UNDERCUT,
    WORLDS,
    Interventions,
    Plan,
    Scenario,
    interventions_from,
)
from apex.ingestion.runs import code_version
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.storage.repositories import ghosts
from apex.storage.repositories.run_boards import load_run
from apex.strategy.optimiser import COMPOUNDS
from apex.streaming.ghost_following import SWITCHED_OFF
from apex.streaming.labels import run_state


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
        "--plan",
        default=REAL_PLAN,
        help="stops after the lap, e.g. 25:hard,41:soft; none stays out; real (the default)"
        " keeps the real stops",
    )
    _intervention_options(create)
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
    revise.add_argument(
        "--clear-interventions",
        action="store_true",
        help="drop the rival, safety-car and team parts",
    )
    _intervention_options(revise)
    compared = kinds.add_parser(
        "compare", help=f"2 to {MAX_COMPARED} stored ghosts of one moment, on the same draws"
    )
    compared.add_argument("scenario_ids", type=uuid.UUID, nargs="+")
    compared.add_argument(
        "--no-robustness", action="store_true", help="skip the changed-assumption runs"
    )
    compared.add_argument("--json", action="store_true")
    follow = kinds.add_parser("follow", help="ask a run going on for a ghost that follows it")
    follow.add_argument("--run", type=uuid.UUID, required=True, help="see apex live status")
    follow.add_argument("--driver", required=True)
    follow.add_argument("--plan", required=True, help="now:hard, 25:hard,41:soft or none")
    follow.add_argument("--name", default="")
    followed = kinds.add_parser("followed", help="the ghosts of a run and how they stand")
    followed.add_argument("--run", type=uuid.UUID, required=True)
    end = kinds.add_parser("end", help="ask a run to end a followed ghost")
    end.add_argument("--run", type=uuid.UUID, required=True)
    end.add_argument("follow_id", type=uuid.UUID)
    copy = kinds.add_parser("copy", help="a copy of a stored ghost under another name")
    copy.add_argument("scenario_id", type=uuid.UUID)
    copy.add_argument("--name", default="")


def _intervention_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("interventions (Milestone 31)")
    group.add_argument("--rival", help="place the next stop against this rival's next stop")
    group.add_argument("--move", choices=(UNDERCUT, OVERCUT), default=UNDERCUT)
    group.add_argument(
        "--rival-laps",
        type=int,
        default=1,
        help=f"laps before (undercut) or after (overcut) the rival's stop, 1 to {MAX_RIVAL_LAPS}",
    )
    group.add_argument("--rival-tyre", choices=COMPOUNDS, help="tyre for that stop")
    group.add_argument(
        "--sc-window", help="stop if a safety car or VSC starts on these laps, 20-30"
    )
    group.add_argument("--sc-tyre", choices=COMPOUNDS, help="tyre fitted under it")
    group.add_argument(
        "--sc-extra",
        action="store_true",
        help="an extra stop (default: the next planned stop is made then)",
    )
    group.add_argument("--mate-plan", help="the teammate's stops after the lap; real keeps them")
    group.add_argument("--team-order", type=int, help="from this lap the teammate lets the car by")
    group.add_argument(
        "--order-for-mate", action="store_true", help="the car lets the teammate by instead"
    )


def _interventions(args: argparse.Namespace) -> Interventions:
    return interventions_from(
        args.rival,
        args.move,
        args.rival_laps,
        args.rival_tyre,
        args.sc_window,
        args.sc_tyre,
        args.sc_extra,
        args.mate_plan,
        args.team_order,
        args.order_for_mate,
    )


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
    _print_interventions(result.get("interventions", {}))
    trust = result.get("trust", {})
    for name, line in trust.get("corrected_finish", {}).items():
        place = line["position"]
        print(
            f"  {name}, corrected finishing range (10-90 %): {place['p10']:.0f} to"
            f" {place['p90']:.0f}"
        )
    for text in trust.get("text", []):
        print(f"  record: {text}")
    for title in ("warnings", "notes", "assumptions"):
        for text in result[title]:
            print(f"  {title[:-1]}: {text}")
    print(f"  calculated in {row['seconds']:.1f} s; result {row['ghost_result_id']}")


def _share(value: float | None) -> str:
    return "unknown" if value is None else f"{value:.0%}"


def _print_interventions(parts: dict[str, Any]) -> None:
    rival = parts.get("rival")
    if rival:
        stop = rival["rival_stop"]
        print(
            f"  {rival['kind']} against {rival['rival']}: its next stop lap {stop['lap']}"
            f" ({stop['source']}), ghost stops lap {rival['ghost_stop_lap']}; ahead of it after"
            f" both stops: {_share(rival['p_ahead'])}"
            f" (baseline {_share(rival['baseline']['p_ahead'])}),"
            f" at the flag {_share(rival['p_ahead_at_flag'])}"
        )
        if rival["p_cover"] is not None:
            print(
                f"    rival covers with chance {_share(rival['p_cover'])}: ahead"
                f" {_share(rival['covers']['p_ahead'])} if it does,"
                f" {_share(rival['keeps_plan']['p_ahead'])} if not"
            )
        for note in rival["notes"]:
            print(f"    note: {note}")
    rule = parts.get("neutral")
    if rule:
        print(
            f"  safety-car stop (laps {rule['first']}-{rule['last']}, {rule['compound']}):"
            f" fired in {_share(rule['p_fired'])} of the simulated races"
        )
    team = parts.get("team")
    if team:
        gained = team["team_points_gained"]
        print(
            f"  teammate {team['teammate']} plan {team['plan']} (real {team['real_plan']}):"
            f" P{team['baseline_finish']['position_mean']:.2f} ->"
            f" P{team['ghost_finish']['position_mean']:.2f}; team points"
            f" {team['team_points_baseline']:.2f} -> {team['team_points_ghost']:.2f}"
            f" ({gained['mean']:+.2f}, 90 %: {gained['low']:+.2f} to {gained['high']:+.2f})"
        )


def _print_comparison(found: dict[str, Any]) -> None:
    branch = found["branch"]
    print(
        f"[{found['label']}] {branch['event_id']} {branch['driver_id']} from the end of lap"
        f" {branch['lap']}; world {found['world']}; {found['iterations']} simulated races each,"
        f" the same for every plan"
    )
    for plan in sorted(found["plans"], key=lambda p: p["rank"]):
        i = plan["index"]
        print(
            f"  {plan['rank']}. {plan['name']} ({plan['plan']}): {plan['points_mean']:.2f} points,"
            f" P{plan['position_mean']:.2f}, best place in {found['p_best'][i]:.0%} of races"
        )
    robust = found.get("robustness")
    if robust:
        if robust["robust"]:
            print("  robust: no changed assumption makes another plan clearly better")
        else:
            print("  not robust: another plan is better if " + "; ".join(robust["changed_by"]))
        for note in robust["notes"]:
            print(f"  note: {note}")


def _print_followed(row: dict[str, Any]) -> None:
    result = row["result"]
    follow, gained = result["follow"], result["effect"]
    print(
        f"  lap {row['known_lap']} (race time {row['known_at']:%H:%M:%S} UTC), HYPOTHETICAL:"
        f" stops made {follow['stops_made']}, from lap {follow['first_lap']}"
    )
    past = follow["past"][-1]
    print(
        f"  now P{past['place']:.0f}, the real car P{past['real_place']};"
        f" {past['time_gained_s']:+.1f} s gained on it so far"
    )
    for name in ("baseline", "ghost"):
        line = result["timelines"][name]
        done = line["finish"]
        print(
            f"  {name}: stops to come {line['plan']}: P{done['position_mean']:.2f} (10-90 %:"
            f" {done['position']['p10']:.0f} to {done['position']['p90']:.0f}),"
            f" {done['points_mean']:.2f} points"
        )
    print(f"  baseline from {follow['baseline_from']}")
    places, points = gained["places_gained"], gained["points_gained"]
    print(f"  ghost against baseline: {places['mean']:+.2f} places, {points['mean']:+.2f} points")
    for text in [*result["trust"]["text"], *result["warnings"]]:
        print(f"  note: {text}")


def _follow(args: argparse.Namespace, settings: Settings) -> int:
    """Ask a run for a followed ghost, show its ghosts or end one."""
    engine = create_engine_from_settings(settings)
    assert_schema_current(engine)
    now = SystemClock().now()
    found = load_run(engine, args.run)
    if found is None:
        raise LookupError(f"no run {args.run}")
    if args.ghost_command == "followed":
        for row in ghosts.follows(engine, args.run):
            reason = "" if row["reason"] is None else f" ({row['reason']})"
            state = f"{row['status']}{reason}"
            print(f"{row['ghost_follow_id']}  {row['driver_id']} {row['plan']}: {state}")
            made = row["ghost_scenario_id"]
            latest = None if made is None else ghosts.latest_known(engine, made)
            if latest is not None:
                _print_followed(latest)
        return 0
    if args.ghost_command == "end":
        if not ghosts.ask_stop(engine, args.run, args.follow_id):
            raise LookupError("no such ghost is being followed")
        print("asked the run to end it")
        return 0
    if not settings.follow_ghosts:
        raise ValueError(SWITCHED_OFF)
    if run_state(found, now) != "running":
        raise ValueError("this run is not going on")
    plan_from(args.plan, 1)
    try:
        key = ghosts.ask_follow(engine, args.run, args.driver, args.plan, args.name, now)
    except IntegrityError as error:
        raise LookupError(f"no driver {args.driver}") from error
    print(f"asked for ghost {key}; see: apex ghost followed --run {args.run}")
    return 0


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
    if command in ("follow", "followed", "end"):
        return _follow(args, settings)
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
        interventions = _interventions(args)
        plan = (
            ()
            if interventions.rival is not None
            else desk.plan_of(args.event, args.lap, args.driver, args.plan)
        )
        scenario = Scenario(
            args.event,
            args.lap,
            args.driver,
            plan,
            args.world,
            args.iterations,
            args.seed,
            args.name,
            interventions=interventions,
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
        elif stored["run_id"] is not None:
            _print_followed(latest)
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
    if command == "compare":
        found = desk.compare(args.scenario_ids, not args.no_robustness)
        if args.json:
            print(json.dumps(found, indent=1, default=str))
        else:
            _print_comparison(found)
        return 0
    if command in ("revise", "copy"):
        if command == "copy":
            stored = desk.duplicate(args.scenario_id, args.name)
        else:
            old = desk.stored(args.scenario_id)
            event, lap = str(old["session_id"])[:7], args.lap or int(old["branch_lap"])
            new_plan: Plan | None = (
                None
                if args.plan is None
                else desk.plan_of(event, lap, str(old["driver_id"]), args.plan)
            )
            added = _interventions(args)
            changes: dict[str, Any] = {
                key: value
                for key, value in (
                    ("plan", new_plan),
                    (
                        "interventions",
                        Interventions() if args.clear_interventions else None,
                    ),
                    ("world", args.world),
                    ("iterations", args.iterations),
                    ("seed", args.seed),
                    ("lap", args.lap),
                    ("name", args.name),
                )
                if value is not None
            }
            if not added.empty():
                changes["interventions"] = added
                if added.rival is not None:
                    changes["plan"] = ()
            stored = desk.revise(args.scenario_id, **changes)
        print(f"stored ghost {stored['ghost_scenario_id']}: {stored['name']}")
        print(f"  from {args.scenario_id}, which is unchanged")
        for warning in stored["warnings"]:
            print(f"  warning: {warning}")
        return 0
    raise AssertionError(f"unknown ghost command {command}")  # pragma: no cover


__all__ = ["add_commands", "run"]
