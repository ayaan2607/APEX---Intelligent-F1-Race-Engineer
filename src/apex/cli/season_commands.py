"""``apex season``: is APEX still right this season, and which adapted models to register?"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import polars as pl

from apex.core.clock import SystemClock
from apex.core.settings import Settings
from apex.ingestion.runs import code_version
from apex.models.aux_registry import AuxConfig, load_aux_data
from apex.models.neutral_share import check_share, choose_share, compare
from apex.models.pit_loss import NEUTRAL_KINDS
from apex.models.season_check import (
    FAMILIES,
    SHARE_PRIORS,
    WAYS,
    Family,
    check_drift,
    check_family,
    load_families,
)
from apex.models.season_registry import passing_ways, register_adapted
from apex.models.stop_truth import (
    PRESENT,
    better,
    choose_variant,
    errors,
    known_races,
    measured,
    variant,
)
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.strategy.calibration_registry import load_window_calibration
from apex.strategy.season_eval import (
    PLANNER_FAMILIES,
    REPLACEMENTS,
    SeasonConfig,
    after,
    score_season,
    summarise_season,
)


def add_commands(commands: Any) -> None:
    """Add the ``season`` command group."""
    season = commands.add_parser("season", help="test the models on a new season, race by race")
    kinds = season.add_subparsers(dest="season_command", required=True)
    for name, text in (
        ("models", "every model: unchanged against four ways of adapting it"),
        ("strategy", "simulation, undercuts and pit advice: old against adapted planner"),
        ("drift", "warn when a model has become less accurate during the season"),
    ):
        parser = kinds.add_parser(name, help=text)
        parser.add_argument("--season", type=int, required=True)
        parser.add_argument("--first", type=int, default=1, help="first race to score")
        parser.add_argument(
            "--last", type=int, required=True, help="last race to score; nothing later is read"
        )
        parser.add_argument("--train-from", type=int, default=2023, help="first season to learn")
        parser.add_argument("--output", type=Path, default=None, help="write the report as JSON")
        if name != "drift":
            parser.add_argument(
                "--ways",
                nargs="+",
                type=_way,
                default=[],
                metavar="MODEL=WAY",
                help="how each model uses the new season, e.g. start=weighted_10",
            )
        if name != "strategy":
            parser.add_argument("--families", nargs="+", choices=FAMILIES, default=list(FAMILIES))
        else:
            parser.add_argument("--iterations", type=int, default=SeasonConfig.iterations)
            parser.add_argument("--seed", type=int, default=SeasonConfig.seed)
            parser.add_argument("--workers", type=int, default=1, help="processes")
            parser.add_argument("--no-decisions", action="store_true", help="skip pit decisions")
            parser.add_argument(
                "--keep-planner",
                action="store_true",
                help="the adapted planner keeps the old tyre curve, pace window and calibration",
            )
    share = kinds.add_parser(
        "share", help="pit loss: neutralised share updated during the season (design check)"
    )
    share.add_argument("--seasons", type=int, nargs="+", required=True, help="seasons to predict")
    share.add_argument("--prior-stops", type=float, nargs="+", default=list(SHARE_PRIORS))
    share.add_argument("--split", action="store_true", help="a share each for safety car and VSC")
    share.add_argument("--output", type=Path, default=None, help="write the races as JSON")
    truth = kinds.add_parser(
        "stop-check", help="judge the stop-loss measurements on generated races with a known loss"
    )
    truth.add_argument("--races", type=int, default=200)
    truth.add_argument("--seeds", type=int, nargs=2, default=[1, 2], help="choosing, confirming")
    truth.add_argument("--output", type=Path, default=None, help="write the errors as JSON")
    register = kinds.add_parser(
        "register", help="register the adapted models that passed the frozen rules"
    )
    register.add_argument("--models", type=Path, required=True, help="report of season models")
    register.add_argument("--strategy", type=Path, required=True, help="report of season strategy")
    register.add_argument("--dry-run", action="store_true", help="only print what passes")
    register.add_argument("--no-mlflow", action="store_true", help="do not log to MLflow")


def _way(text: str) -> tuple[str, str]:
    family, _, way = text.partition("=")
    if family not in FAMILIES or way not in {w.name for w in WAYS}:
        raise argparse.ArgumentTypeError(f"expected MODEL=WAY, got {text!r}")
    return family, way


def _events(args: argparse.Namespace) -> tuple[str, ...]:
    return tuple(f"{args.season}-{n:02d}" for n in range(args.first, args.last + 1))


def _print_family(name: str, report: dict[str, Any]) -> None:
    print(f"{name} ({report['loss']}), {report['ways']['old']['races']} races")
    for way, row in (report["baselines"] | report["ways"]).items():
        inside = row["coverage_0.8"]
        text = f"  {way:<17} {row['loss']:.5f}"
        text += f"  in 80% interval {100 * inside:.1f}%" if inside is not None else ""
        if "against_old" in row:
            d = row["against_old"]
            text += f"  against old {d['mean']:+.5f} [{d['low']:+.5f}, {d['high']:+.5f}]"
        print(text + ("  <- chosen" if way == report["chosen"] else ""))
    if report["skipped"]:
        print(f"  without data: {', '.join(report['skipped'])}")


def _drift(args: argparse.Namespace, families: Sequence[Family]) -> dict[str, Any]:
    """Print the latest state of every model; return all races."""
    report = {}
    for family in families:
        rows = check_drift(family, args.season, f"{args.season}-{args.last:02d}")
        report[family.name] = rows.to_dicts()
        if rows.is_empty():
            print(f"{family.name:<14} no races yet")
            continue
        now = rows.row(-1, named=True)
        state = f"WARNING: {'; '.join(now['warnings'])}" if now["warnings"] else "ok"
        print(
            f"{family.name:<14} {now['event_id']}  {family.loss} {now['loss']:.4f}"
            f" (last season {now['expected']:.4f})  {state}"
        )
        earlier = rows.filter(pl.col("warnings").list.len() > 0)["event_id"].to_list()
        if earlier:
            print(f"{'':<14} warned after: {', '.join(earlier)}")
    return report


def _write(path: Path | None, report: dict[str, Any]) -> None:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        print(f"report written to {path}")


def _register(args: argparse.Namespace, settings: Settings) -> int:
    """Apply the frozen rules to the two final reports and register what passes."""
    models = json.loads(args.models.read_text(encoding="utf-8"))
    strategy = json.loads(args.strategy.read_text(encoding="utf-8"))
    ways = passing_ways(models, strategy)
    for name, way in models["ways"].items():
        print(f"{name:<14} {way:<12} {'register' if name in ways else 'keep registered'}")
    if args.dry_run or not ways:
        return 0
    season = int(models["season"])
    seasons = (*models["train_seasons"], season)
    last = models["events"][-1]
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        names = [n for n in ways if n != "pace"]
        families = {
            f.name: f for f in load_families(engine, settings.data_dir, seasons, last, names)
        }
        versions = register_adapted(
            engine,
            settings.data_dir,
            families,
            ways,
            models["families"],
            season,
            after(last),
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
        print(json.dumps(versions, indent=1))
        return 0
    finally:
        engine.dispose()


def _share(args: argparse.Namespace, settings: Settings) -> int:
    """Predict each season race by race with and without the in-season share update."""
    last = max(args.seasons)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        config = AuxConfig(
            pit_seasons=tuple(range(2018, last + 1)),
            seasons=tuple(range(2023, max(last, 2023) + 1)),
        )
        stops = load_aux_data(engine, settings.data_dir, config).stops
    finally:
        engine.dispose()
    stops = stops.filter(pl.col("season") <= last)
    parts = [
        check_share(stops, s, args.prior_stops, args.split, log=lambda _: None)
        for s in args.seasons
    ]
    races = pl.concat([p for p in parts if p.height])
    report: dict[str, Any] = {
        "seasons": args.seasons,
        "split": args.split,
        "code_version": code_version(),
        "races": races.to_dicts(),
        "compare": {c: compare(races, c) for c in races.columns if c.startswith("k_")},
        "chosen": choose_share(races),
    }
    old = float(races["old"].mean())  # type: ignore[arg-type]
    print(f"{races.height} races with a neutralised stop; old {old:.3f} s")
    for column, row in report["compare"].items():
        print(
            f"  {column:<7} {row['mean']:.3f} s ({100 * row['change']:+.2f} %)"
            f"  better {row['better']}, tied {row['tied']}, worse {row['worse']}"
        )
    print(f"chosen: {report['chosen']}")
    _write(args.output, report)
    return 0


def _stop_check(args: argparse.Namespace) -> int:
    """Choose a stop-loss measurement on one set of generated races, confirm it on another."""
    report: dict[str, Any] = {"races": args.races, "code_version": code_version()}
    chosen: tuple[float, bool] | None = None
    for part, seed in zip(("choose", "confirm"), args.seeds, strict=True):
        table = measured(*known_races(args.races, seed))
        found = errors(table)
        kinds = {k: errors(table.filter(pl.col("kind") == k)) for k in NEUTRAL_KINDS}
        report[part] = {"seed": seed, "stops": table.height, "errors": found, "by_kind": kinds}
        print(f"{part}: {table.height} stops, {found[PRESENT]['stops']:.0f} measured by all")
        for name, row in found.items():
            print(
                f"  {name:<9} error {row['mae']:6.2f} s  bias {row['bias']:+6.2f} s"
                f"  measures {row['measured']:.0f} ({row['mae_measured']:.2f} s)"
            )
        if part == "choose":
            chosen = choose_variant(found)
            report["chosen"] = None if chosen is None else variant(*chosen)
            print(f"chosen: {report['chosen']}")
        else:
            report["confirmed"] = chosen is not None and better(found, variant(*chosen))
            print(f"confirmed: {report['confirmed']}")
    _write(args.output, report)
    return 0


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Run one of the checks, or register what passed."""
    if args.season_command == "stop-check":
        return _stop_check(args)
    if args.season_command == "register":
        return _register(args, settings)
    if args.season_command == "share":
        return _share(args, settings)
    events = _events(args)
    before = tuple(range(args.train_from, args.season))
    head = {
        "season": args.season,
        "events": list(events),
        "train_seasons": list(before),
        "code_version": code_version(),
        "ways": dict(getattr(args, "ways", [])),
    }
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        if args.season_command == "drift":
            families = load_families(
                engine, settings.data_dir, (*before, args.season), events[-1], args.families
            )
            _write(args.output, {**head, "drift": _drift(args, families)})
            return 0
        if args.season_command == "models":
            report: dict[str, Any] = {}
            for family in load_families(
                engine, settings.data_dir, (*before, args.season), events[-1], args.families
            ):
                way = dict(args.ways).get(family.name)
                compared = [w for w in WAYS if way is None or w.name in ("old", way)]
                report[family.name] = check_family(
                    family, args.season, events, compared, log=lambda _: None
                ).report()
                _print_family(family.name, report[family.name])
            _write(args.output, {**head, "families": report})
            return 0
        config = SeasonConfig(
            season=args.season,
            train_seasons=before,
            targets=events,
            last_event=events[-1],
            iterations=args.iterations,
            seed=args.seed,
            workers=args.workers,
            decisions=not args.no_decisions,
            ways={k: v for k, v in args.ways if REPLACEMENTS.get(k, k) in PLANNER_FAMILIES},
            refit_planner=not args.keep_planner,
        )
        calibration, version = load_window_calibration(engine, settings.data_dir)
        scores = score_season(engine, settings.data_dir, config, calibration)
        summary = {**head, "window_calibration": version, **summarise_season(scores)}
        print(json.dumps({k: v for k, v in summary.items() if k != "skipped"}, indent=1))
        _write(args.output, summary)
        if args.output is not None:
            for name in ("simulation", "forecasts", "undercuts", "decisions"):
                frame = getattr(scores, name)
                if frame.width:
                    frame.write_parquet(
                        args.output.with_name(f"{args.output.stem}_{name}.parquet")
                    )
        return 0
    finally:
        engine.dispose()
