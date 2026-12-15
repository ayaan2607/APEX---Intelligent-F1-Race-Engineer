"""The ``apex`` command line.

Usage::

    apex ingest jolpica --seasons 2018-2026 [--refresh]
    apex ingest openf1 --seasons 2023-2026 [--refresh] [--events 2024-01,2024-02]
    apex ingest jolpica-timing --seasons 2018-2022 [--refresh] [--events 2019-01]
    apex ingest telemetry --seasons 2024 [--events 2024-01] [--sessions R,Q]
                          [--kinds car_data,location] [--refresh]
    apex report quality --season 2024
    apex report telemetry --season 2024
    apex report reconciliation --season 2024 [--refresh]
    apex features build --seasons 2023-2025 [--events 2024-01] [--refresh]
    apex models tyre evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models tyre train [--selection-seasons 2023-2024] [--test-seasons 2025]
                           [--no-mlflow]
    apex models pace evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models pace train [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models aux evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models aux train [--selection-seasons 2023-2024] [--test-seasons 2025]
                           [--no-mlflow]
    apex models practice evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models practice train [--selection-seasons 2023-2024] [--test-seasons 2025]
                               [--no-mlflow]
    apex practice priors --event 2025-05 [--version 1]
    apex report models
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

from apex import __version__
from apex.core.clock import SystemClock
from apex.core.rate_limit import RateLimit, RateLimiter, system_sleep
from apex.core.settings import ConfigurationError, Settings
from apex.domain.enums import SessionType, TelemetryKind
from apex.domain.identifiers import EVENT_ID_PATTERN
from apex.domain.lineage import parse_lineage
from apex.domain.rules import load_season_rules
from apex.domain.timezones import CircuitTimezones, parse_timezones
from apex.ingestion.historical_events import (
    EventBuildConfig,
    build_events,
    event_log_lines,
    format_event_log,
)
from apex.ingestion.jolpica_reference import JolpicaIngestConfig, ingest_jolpica_reference
from apex.ingestion.jolpica_timing import JolpicaTimingConfig, ingest_jolpica_timing
from apex.ingestion.openf1_timing import OpenF1IngestConfig, ingest_openf1_timing
from apex.ingestion.reconciliation import format_reconciliation, reconcile_season
from apex.ingestion.runs import code_version
from apex.ingestion.telemetry import TelemetryConfig, ingest_telemetry
from apex.ingestion.telemetry_report import format_manifest, manifest_lines
from apex.ingestion.timing_quality import format_report, timing_quality
from apex.models.anomaly import AnomalyConfig
from apex.models.aux_registry import AuxConfig, evaluate_aux, load_aux_data, train_aux_models
from apex.models.pace_registry import (
    evaluate_all,
    load_pace_laps,
    load_retirements,
    train_pace_model,
)
from apex.models.pace_training import PaceConfig
from apex.models.practice_registry import (
    PracticeConfig,
    evaluate_practice,
    load_practice_data,
    load_practice_model,
    train_practice_model,
    weekend_inputs,
)
from apex.models.registry import format_model_versions, model_versions, train_tyre_model
from apex.models.tyre_training import TyreConfig, evaluate, load_laps
from apex.sources.http import PoliteHttpClient
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.streaming.features import (
    DEFAULT_SESSION_TYPES,
    FeatureBuildConfig,
    build_features,
    feature_file_lines,
    format_feature_files,
)
from apex.streaming.replay import replay_session

CONFIG_DIR = Path("config")
USER_AGENT = f"APEX-F1-Research/{__version__}"
"""Identifies the client as Jolpica requires; deliberately contains no personal data."""


def parse_seasons(text: str) -> tuple[int, ...]:
    """Parse ``2024``, ``2018-2026`` or ``2019,2021-2022`` into sorted unique years.

    Raises:
        argparse.ArgumentTypeError: If the text is not a valid season list.
    """
    years: set[int] = set()
    try:
        for part in text.split(","):
            if "-" in part:
                first, last = (int(p) for p in part.split("-", 1))
                if last < first:
                    raise ValueError
                years.update(range(first, last + 1))
            else:
                years.add(int(part))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid season list {text!r}") from exc
    if not years or min(years) < 1950 or max(years) > 2100:
        raise argparse.ArgumentTypeError("seasons must be between 1950 and 2100")
    return tuple(sorted(years))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="apex", description="APEX command line")
    parser.add_argument("--version", action="version", version=f"apex {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    ingest = commands.add_parser("ingest", help="load data from a provider")
    providers = ingest.add_subparsers(dest="provider", required=True)
    jolpica = providers.add_parser("jolpica", help="reference data from the Jolpica F1 API")
    jolpica.add_argument("--seasons", type=parse_seasons, required=True)
    jolpica.add_argument("--refresh", action="store_true", help="ignore cached responses")
    jolpica.add_argument(
        "--max-age-hours",
        type=float,
        default=24.0,
        help="cache lifetime for the current season (default 24)",
    )
    openf1 = providers.add_parser("openf1", help="session timing data from OpenF1 (2023+)")
    openf1.add_argument("--seasons", type=parse_seasons, required=True)
    openf1.add_argument("--refresh", action="store_true", help="ignore cached responses")
    openf1.add_argument(
        "--events", type=parse_event_ids, default=None, help="only these events, e.g. 2024-01"
    )
    jolpica_timing = providers.add_parser(
        "jolpica-timing", help="race laps, pit stops and results from Jolpica (2018-2022)"
    )
    jolpica_timing.add_argument("--seasons", type=parse_seasons, required=True)
    jolpica_timing.add_argument("--refresh", action="store_true", help="ignore cached responses")
    jolpica_timing.add_argument(
        "--events", type=parse_event_ids, default=None, help="only these events, e.g. 2019-01"
    )
    telemetry = providers.add_parser(
        "telemetry", help="car data and location from OpenF1 to Parquet (2023+)"
    )
    telemetry.add_argument("--seasons", type=parse_seasons, required=True)
    telemetry.add_argument(
        "--events", type=parse_event_ids, default=None, help="only these events, e.g. 2024-01"
    )
    telemetry.add_argument(
        "--sessions",
        type=parse_session_types,
        default=None,
        help="only these session types, e.g. R,Q (FP1,FP2,FP3,SQ,S,Q,R)",
    )
    telemetry.add_argument(
        "--kinds",
        type=parse_kinds,
        default=(TelemetryKind.CAR_DATA, TelemetryKind.LOCATION),
        help="streams to load (default car_data,location)",
    )
    telemetry.add_argument(
        "--refresh", action="store_true", help="re-download cached windows and rebuild files"
    )
    events = commands.add_parser("events", help="canonical replay events")
    event_commands = events.add_subparsers(dest="events_command", required=True)
    build = event_commands.add_parser(
        "build", help="generate replay events from stored OpenF1 timing (2023+)"
    )
    build.add_argument("--seasons", type=parse_seasons, required=True)
    build.add_argument(
        "--events", type=parse_event_ids, default=None, help="only these events, e.g. 2024-01"
    )
    build.add_argument(
        "--sessions", type=parse_session_types, default=None, help="only these session types"
    )
    build.add_argument(
        "--refresh", action="store_true", help="replace stored events that would change"
    )
    features = commands.add_parser("features", help="as-of feature sets")
    feature_commands = features.add_subparsers(dest="features_command", required=True)
    features_build = feature_commands.add_parser(
        "build", help="build the per-lap feature set from stored events"
    )
    features_build.add_argument("--seasons", type=parse_seasons, required=True)
    features_build.add_argument(
        "--events", type=parse_event_ids, default=None, help="only these events, e.g. 2024-01"
    )
    features_build.add_argument(
        "--sessions",
        type=parse_session_types,
        default=DEFAULT_SESSION_TYPES,
        help="session types (default R,S)",
    )
    features_build.add_argument(
        "--refresh", action="store_true", help="rebuild sessions whose inputs are unchanged"
    )
    models = commands.add_parser("models", help="predictive models")
    model_kinds = models.add_subparsers(dest="model", required=True)
    for kind, kind_help in (
        ("tyre", "M01 tyre model"),
        ("pace", "M02 next-lap pace model and the anomaly detector"),
        ("aux", "auxiliary models: pit loss, safety car, overtaking, weather"),
        ("practice", "M03 race-day pace and tyre-wear priors from practice"),
    ):
        _add_model_commands(model_kinds.add_parser(kind, help=kind_help))
    practice = commands.add_parser("practice", help="practice intelligence")
    practice_commands = practice.add_subparsers(dest="practice_command", required=True)
    priors = practice_commands.add_parser(
        "priors", help="race-day priors of one weekend from the registered practice model"
    )
    priors.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    priors.add_argument("--version", type=int, default=None, help="model version (latest)")
    replay = commands.add_parser(
        "replay", help="replay stored events through the race-state engine"
    )
    replay.add_argument("--session", required=True, help="session id, e.g. 2024-01-R")
    replay.add_argument(
        "--delay-seed",
        type=int,
        default=None,
        help="also replay with seeded random delivery delays and compare final states",
    )
    report = commands.add_parser("report", help="report on stored data")
    reports = report.add_subparsers(dest="report", required=True)
    quality = reports.add_parser("quality", help="timing data quality for a season")
    quality.add_argument("--season", type=int, required=True)
    reconciliation = reports.add_parser(
        "reconciliation",
        help="compare Jolpica with stored OpenF1 timing (2023+); fetches Jolpica data "
        "not yet cached",
    )
    reconciliation.add_argument("--season", type=int, required=True)
    reconciliation.add_argument("--refresh", action="store_true", help="ignore cached responses")
    telemetry_report = reports.add_parser(
        "telemetry", help="per-session telemetry download manifest for a season"
    )
    telemetry_report.add_argument("--season", type=int, required=True)
    reports.add_parser("models", help="registered model versions")
    features_report = reports.add_parser("features", help="per-session feature files")
    features_report.add_argument("--season", type=int, required=True)
    events_report = reports.add_parser(
        "events", help="per-session event log and last replay for a season"
    )
    events_report.add_argument("--season", type=int, required=True)
    return parser


def parse_session_types(text: str) -> frozenset[SessionType]:
    """Parse ``R,Q`` into session types.

    Raises:
        argparse.ArgumentTypeError: If a type is unknown.
    """
    try:
        types = frozenset(
            SessionType(part.strip().upper()) for part in text.split(",") if part.strip()
        )
    except ValueError as exc:
        allowed = ",".join(t.value for t in SessionType)
        raise argparse.ArgumentTypeError(f"invalid session types {text!r}; use {allowed}") from exc
    if not types:
        raise argparse.ArgumentTypeError("no session types given")
    return types


def parse_kinds(text: str) -> tuple[TelemetryKind, ...]:
    """Parse ``car_data,location`` into telemetry streams.

    Raises:
        argparse.ArgumentTypeError: If a stream is unknown.
    """
    try:
        kinds = tuple(
            dict.fromkeys(TelemetryKind(part.strip()) for part in text.split(",") if part.strip())
        )
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid kinds {text!r}; use car_data,location") from exc
    if not kinds:
        raise argparse.ArgumentTypeError("no kinds given")
    return kinds


def parse_event_ids(text: str) -> frozenset[str]:
    """Parse ``2024-01,2024-02`` into event ids.

    Raises:
        argparse.ArgumentTypeError: If an id is not ``YYYY-RR``.
    """
    ids = frozenset(part.strip() for part in text.split(",") if part.strip())
    if not ids or not all(re.fullmatch(EVENT_ID_PATTERN, i) for i in ids):
        raise argparse.ArgumentTypeError(f"invalid event list {text!r}; use YYYY-RR")
    return ids


def _jolpica_http(settings: Settings, clock: SystemClock) -> PoliteHttpClient:
    limiter = RateLimiter(
        [
            RateLimit(settings.jolpica_requests_per_second, timedelta(seconds=1)),
            RateLimit(settings.jolpica_requests_per_hour, timedelta(hours=1)),
        ],
        clock,
        system_sleep,
    )
    return PoliteHttpClient(
        base_url=settings.jolpica_base_url, user_agent=USER_AGENT, limiter=limiter, clock=clock
    )


def _timezones() -> CircuitTimezones:
    return parse_timezones(
        (CONFIG_DIR / "reference" / "circuit_timezones.toml").read_text(encoding="utf-8")
    )


def _ingest_jolpica_timing(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        http = _jolpica_http(settings, clock)
        try:
            summary = ingest_jolpica_timing(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                config=JolpicaTimingConfig(
                    seasons=args.seasons,
                    events=tuple(sorted(args.events)) if args.events else None,
                    refresh=args.refresh,
                ),
                clock=clock,
                timezones=_timezones(),
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _report_reconciliation(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        http = _jolpica_http(settings, clock)
        try:
            outcome = reconcile_season(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                year=args.season,
                clock=clock,
                timezones=_timezones(),
                refresh=args.refresh,
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    print(format_reconciliation(args.season, outcome.comparisons))
    summary = outcome.summary
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _ingest_jolpica(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        http = _jolpica_http(settings, clock)
        try:
            summary = ingest_jolpica_reference(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                config=JolpicaIngestConfig(
                    seasons=args.seasons,
                    refresh=args.refresh,
                    current_season_max_age=timedelta(hours=args.max_age_hours),
                ),
                clock=clock,
                lineage=parse_lineage(
                    (CONFIG_DIR / "reference" / "team_lineage.toml").read_text(encoding="utf-8")
                ),
                rules=load_season_rules(CONFIG_DIR / "regulations"),
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _ingest_openf1(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        http = _openf1_http(settings, clock)
        try:
            summary = ingest_openf1_timing(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                config=OpenF1IngestConfig(
                    seasons=args.seasons, refresh=args.refresh, event_ids=args.events
                ),
                clock=clock,
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _openf1_http(settings: Settings, clock: SystemClock) -> PoliteHttpClient:
    limiter = RateLimiter(
        [
            RateLimit(settings.openf1_requests_per_second, timedelta(seconds=1)),
            RateLimit(settings.openf1_requests_per_minute, timedelta(minutes=1)),
        ],
        clock,
        system_sleep,
    )
    return PoliteHttpClient(
        base_url=settings.openf1_base_url,
        user_agent=USER_AGENT,
        limiter=limiter,
        clock=clock,
        timeout_s=120.0,
    )


def _ingest_telemetry(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        http = _openf1_http(settings, clock)
        try:
            summary = ingest_telemetry(
                engine=engine,
                http=http,
                raw_root=settings.data_dir / "raw",
                processed_root=settings.data_dir / "processed",
                config=TelemetryConfig(
                    seasons=args.seasons,
                    event_ids=args.events,
                    session_types=args.sessions,
                    kinds=args.kinds,
                    refresh=args.refresh,
                ),
                clock=clock,
            )
        finally:
            http.close()
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _build_events(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        summary = build_events(
            engine,
            EventBuildConfig(
                seasons=args.seasons,
                event_ids=args.events,
                session_types=args.sessions,
                refresh=args.refresh,
            ),
            SystemClock(),
        )
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _build_features(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        summary = build_features(
            engine,
            settings.data_dir / "processed",
            FeatureBuildConfig(
                seasons=args.seasons,
                event_ids=args.events,
                session_types=args.sessions,
                refresh=args.refresh,
            ),
            SystemClock(),
        )
    finally:
        engine.dispose()
    _print_summary(summary.run_id, summary.status, summary.stats, summary.issues)
    return 0 if summary.status == "succeeded" else 1


def _report_features(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        print(format_feature_files(args.season, feature_file_lines(engine, args.season)))
    finally:
        engine.dispose()
    return 0


def _add_model_commands(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="model_command", required=True)
    for name, text in (
        ("evaluate", "race-grouped evaluation and model selection (nothing is saved)"),
        ("train", "evaluate, select, fit on all seasons and register a version"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument(
            "--selection-seasons",
            type=parse_seasons,
            default=TyreConfig.selection_seasons,
            help="seasons for cross-validation and selection (default 2023-2024)",
        )
        command.add_argument(
            "--test-seasons",
            type=parse_seasons,
            default=TyreConfig.test_seasons,
            help="seasons for the one forward test (default 2025)",
        )
        if name == "train":
            command.add_argument(
                "--no-mlflow", action="store_true", help="do not log the run to MLflow"
            )


def _seasons(args: argparse.Namespace) -> tuple[tuple[int, ...], tuple[int, ...]]:
    overlap = set(args.selection_seasons) & set(args.test_seasons)
    if overlap:
        raise ConfigurationError(f"seasons {sorted(overlap)} are both selection and test")
    return tuple(args.selection_seasons), tuple(args.test_seasons)


def _pace_config(args: argparse.Namespace) -> PaceConfig:
    selection, test = _seasons(args)
    return PaceConfig(selection_seasons=selection, test_seasons=test)


def _print_pace(report: dict[str, Any]) -> None:
    pace = report["pace"]
    for section in ("selection", "forward", "unseen_circuits"):
        print(f"\n== {section}")
        for label, rows in pace[section].items():
            print(f"  {label}")
            for row in rows:
                calibration = (
                    f"  cal {row['calibration_error']:.3f}  cov80 {row['coverage_0.8']:.3f}"
                    f"  cov95 {row['coverage_0.95']:.3f}"
                    if row.get("calibration_error") is not None
                    else ""
                )
                print(
                    f"    {row['group']:>20}  n {row['n']:>6}  MAE {row['mae']:.3f}"
                    f"  bias {row['bias']:+.3f}{calibration}"
                )
    print(f"\nchosen: {pace['chosen']}")
    print(f"pace advantage: {pace['advantage']}")
    print("\n== anomaly detector")
    for point in report["anomaly"]["operating_points"]:
        print(
            f"  target {point['target_alarms_per_10h']}/10 car-h: threshold {point['threshold']}, "
            f"test {point['test_alarms_per_10h']}/10 car-h"
        )
        for loss, summary in point["injection"].items():
            print(
                f"    loss {loss} s/lap: detected {summary['detection_rate']}, "
                f"median delay {summary['median_delay_laps']}"
            )
        if "retirements" in point:
            print(f"    retirements: {point['retirements']}")


def _evaluate_pace(args: argparse.Namespace, settings: Settings) -> int:
    config = _pace_config(args)
    laps, excluded = load_pace_laps(settings.data_dir / "processed", config.seasons)
    print(f"{laps.height} clean dry race laps; left out: {excluded}")
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        retirements = load_retirements(engine, config.seasons)
    finally:
        engine.dispose()
    _print_pace(evaluate_all(laps, retirements, config, AnomalyConfig()))
    return 0


def _train_pace(args: argparse.Namespace, settings: Settings) -> int:
    config = _pace_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_pace_model(
            engine,
            settings.data_dir,
            config,
            AnomalyConfig(),
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
    finally:
        engine.dispose()
    if result.report is not None:
        _print_pace(result.report)
    state = "registered" if result.created else "unchanged"
    print(f"pace v{result.pace_version} and anomaly v{result.anomaly_version} {state}")
    return 0


def _aux_config(args: argparse.Namespace) -> AuxConfig:
    selection, test = _seasons(args)
    return AuxConfig(
        seasons=tuple(sorted(set(selection) | set(test))),
        selection_seasons=selection,
        test_seasons=test,
    )


def _print_aux(reports: dict[str, Any]) -> None:
    if "pit_loss" in reports:
        pit = reports["pit_loss"]
        print(f"\n== pit loss ({pit['data']['stops']} stops; chosen {pit['chosen']})")
        for name, result in pit["results"].items():
            for section in ("forward", "leave_one_season_out"):
                for row in result[section]:
                    print(
                        f"  {name:>13} {section:>21} {row['group']:>14}  n {row['n']:>5}"
                        f"  MAE {row['mae']:.2f}  bias {row['bias']:+.2f}"
                        f"  cov80 {row['coverage_0.8']:.3f}  cov95 {row['coverage_0.95']:.3f}"
                    )
    if "safety_car" in reports:
        hazard = reports["safety_car"]
        print(f"\n== safety car {hazard['data']} (chosen {hazard['chosen']})")
        for name, model in hazard["models"].items():
            for group, row in model["per_lap"].items():
                print(
                    f"  {name:>9} {group:>6}  n {row['n']:>5}  events {row['events']:>3}"
                    f"  log loss {row['log_loss']:.4f}  Brier {row['brier']:.4f}"
                )
    if "overtake" in reports:
        passes = reports["overtake"]
        print(f"\n== overtaking {passes['data']} (chosen {passes['chosen']})")
        for section in ("selection", "forward", "unseen_circuits"):
            for name, groups in passes[section].items():
                row = groups["all"]
                print(
                    f"  {section:>15} {name:>15}  log loss {row['log_loss']:.4f}"
                    f"  Brier {row['brier']:.4f}  AP {row.get('average_precision')}"
                    f"  AUC {row.get('roc_auc')}"
                )
    if "weather" in reports:
        station = reports["weather"]
        print(f"\n== weather {station['data']} (chosen {station['chosen']})")
        for section, kinds in station["temperature"].items():
            for kind, table in kinds.items():
                maes = "  ".join(f"{h}min {row['mae']:.2f}" for h, row in table.items())
                print(f"  temperature {section:>21} {kind:>12}  MAE {maes}")
        for section, kinds in station["rain"].items():
            for kind, table in kinds.items():
                losses = "  ".join(
                    f"{h}min {row['all']['log_loss']:.3f}" for h, row in table.items()
                )
                print(f"  rain        {section:>21} {kind:>12}  log loss {losses}")


def _practice_config(args: argparse.Namespace) -> PracticeConfig:
    selection, test = _seasons(args)
    return PracticeConfig(
        seasons=tuple(sorted(set(selection) | set(test))),
        selection_seasons=selection,
        test_seasons=test,
    )


def _print_practice(report: dict[str, Any]) -> None:
    pace, wear = report["pace"], report["wear"]
    print(f"data {report['data']}")
    print(f"\n== race-pace prior (chosen {pace['chosen']}); MAE in s, rank corr. per race")
    for section in ("cv", "forward", "unseen_circuits"):
        for kind, rows in pace[section].items():
            for row in rows:
                rho = row.get("spearman_per_race")
                print(
                    f"  {section:>15} {kind:>6} {row['group']:>12}  n {row['n']:>5}"
                    f"  MAE {row['mae_s']:.3f}  bias {row['bias_s']:+.3f}"
                    f"  cov80 {row['coverage_0.8']:.3f}  cov95 {row['coverage_0.95']:.3f}"
                    + (f"  rho {rho:.3f}" if rho is not None else "")
                )
    print(f"\n== wear prior (chosen {wear['chosen']}); MAE in s/lap, stint MAE in s")
    for split, kinds in [*wear["leave_one_season_out"].items(), ("forward", wear["forward"])]:
        for kind, row in kinds.items():
            print(
                f"  {split:>8} {kind:>8}  n {row['n']:>3}  MAE {row['mae']:.4f}"
                f"  weight {row['weight']:.3f}  stint MAE {row['stints']['mae_s']:.3f}"
                f" ({row['stints']['laps']} laps)"
            )


def _evaluate_practice(args: argparse.Namespace, settings: Settings) -> int:
    config = _practice_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        data = load_practice_data(engine, config)
    finally:
        engine.dispose()
    _print_practice(evaluate_practice(data, config))
    return 0


def _train_practice(args: argparse.Namespace, settings: Settings) -> int:
    config = _practice_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_practice_model(
            engine,
            settings.data_dir,
            config,
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
    finally:
        engine.dispose()
    if result.report is not None:
        _print_practice(result.report)
    state = "registered" if result.created else "unchanged"
    print(f"practice v{result.version} {state}")
    return 0


def _fmt(value: float | None, spec: str = "+.2f") -> str:
    return "-" if value is None else format(value, spec)


def _practice_priors(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        model = load_practice_model(engine, settings.data_dir, args.version)
        inputs = weekend_inputs(engine, args.event, model)
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    priors = model.weekend_priors(
        inputs.event_id, inputs.circuit_id, inputs.drivers, inputs.practice_wear
    )
    print(f"{priors.event_id} at {priors.circuit_id}: priors from sessions before the race")
    if inputs.wet_sessions:
        print(f"  wet sessions left out: {', '.join(inputs.wet_sessions)}")
    print(
        f"\n  race pace, % of a lap vs field median (negative is faster); prior {model.pace.kind}"
    )
    if "longrun" not in model.pace.terms:
        print("  (FP2 long runs are shown for reference; this prior does not use them)")
    print("  driver           prior   80% interval      form   quali  FP2 run (laps)")
    for d in sorted(priors.drivers, key=lambda d: d.pace_pct.estimate):
        p, i = d.pace_pct, d.inputs
        print(
            f"  {d.driver_id:<14} {p.estimate:+6.2f}  [{p.low_80:+.2f}, {p.high_80:+.2f}]"
            f"  {_fmt(i.form):>6}  {_fmt(i.quali):>6}  {_fmt(i.longrun):>6} ({i.longrun_laps})"
        )
    print("\n  compound  wear s/lap  80% interval       offset s  practice wear (laps)")
    for c in priors.compounds:
        w = c.wear
        print(
            f"  {c.compound:<8}  {w.estimate:.3f}     [{w.low_80:+.3f}, {w.high_80:+.3f}]"
            f"  {c.offset_s:+.3f}    {_fmt(c.practice_wear, '.3f')} ({c.practice_laps})"
        )
    return 0


def _evaluate_aux(args: argparse.Namespace, settings: Settings) -> int:
    config = _aux_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        data = load_aux_data(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    _print_aux(evaluate_aux(data, config))
    return 0


def _train_aux(args: argparse.Namespace, settings: Settings) -> int:
    config = _aux_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_aux_models(
            engine,
            settings.data_dir,
            config,
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
    finally:
        engine.dispose()
    _print_aux(result.reports)
    for name, version in result.versions.items():
        state = "registered" if result.created[name] else "unchanged"
        print(f"{name} v{version} {state}")
    return 0


def _tyre_config(args: argparse.Namespace) -> TyreConfig:
    overlap = set(args.selection_seasons) & set(args.test_seasons)
    if overlap:
        raise ConfigurationError(f"seasons {sorted(overlap)} are both selection and test")
    return TyreConfig(selection_seasons=args.selection_seasons, test_seasons=args.test_seasons)


def _print_tables(report: dict[str, object]) -> None:
    for section in ("selection", "forward", "unseen_circuits"):
        tables = report[section]
        assert isinstance(tables, dict)
        print(f"\n== {section}")
        for label, rows in tables.items():
            print(f"  {label}")
            for row in rows:
                cov = (
                    f"  cov80 {row['coverage_0.8']:.3f}  cov95 {row['coverage_0.95']:.3f}"
                    if row.get("coverage_0.8") is not None
                    else ""
                )
                print(
                    f"    {row['bucket']:>6}  n {row['n']:>6}  MAE {row['mae']:.3f}"
                    f"  RMSE {row['rmse']:.3f}  bias {row['bias']:+.3f}{cov}"
                )
    print(f"\nchosen: {report['chosen']}")


def _evaluate_tyre(args: argparse.Namespace, settings: Settings) -> int:
    config = _tyre_config(args)
    laps, excluded = load_laps(settings.data_dir / "processed", config.seasons)
    print(f"{laps.height} clean dry race laps; left out: {excluded}")
    report = evaluate(laps, config)
    _print_tables(report)
    return 0


def _train_tyre(args: argparse.Namespace, settings: Settings) -> int:
    config = _tyre_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_tyre_model(
            engine,
            settings.data_dir,
            config,
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
    finally:
        engine.dispose()
    if result.report is not None:
        _print_tables(result.report)
    state = "registered" if result.created else "unchanged"
    print(f"tyre v{result.version} {state}: {result.artefact}")
    return 0


def _report_models(settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        print(format_model_versions(model_versions(engine)))
    finally:
        engine.dispose()
    return 0


def _replay(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        clock = SystemClock()
        results = [replay_session(engine, args.session, clock)]
        if args.delay_seed is not None:
            results.append(
                replay_session(engine, args.session, clock, gap_monitor=False, record=False)
            )
            results.append(
                replay_session(
                    engine, args.session, clock, delay_seed=args.delay_seed, gap_monitor=False
                )
            )
    finally:
        engine.dispose()
    for result in results:
        monitor = "with gap monitor" if result.gap_monitor else "without gap monitor"
        print(
            f"{result.session_id} {result.arrival_order} ({monitor}): "
            f"{result.final_seq} events applied, state {result.final_state_hash[:16]}, "
            f"{len(result.checkpoints)} snapshots, {result.stats}"
        )
    if len(results) == 3 and results[1].final_state_hash != results[2].final_state_hash:
        print("final states differ between delivery orders", file=sys.stderr)
        return 1
    return 0


def _report_events(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        print(format_event_log(args.season, event_log_lines(engine, args.season)))
    finally:
        engine.dispose()
    return 0


def _report_telemetry(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        print(format_manifest(args.season, manifest_lines(engine, args.season)))
    finally:
        engine.dispose()
    return 0


def _report_quality(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        print(format_report(args.season, timing_quality(engine, args.season)))
    finally:
        engine.dispose()
    return 0


def _print_summary(
    run_id: str, status: str, stats: dict[str, int], issues: dict[str, int]
) -> None:
    print(f"run {run_id}: {status}")
    for key in sorted(stats):
        print(f"  {key}: {stats[key]}")
    for severity in sorted(issues):
        print(f"  quality issues ({severity}): {issues[severity]}")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line.

    Returns:
        Process exit code: 0 on success, 1 on a partial or failed run, 2 on bad
        configuration.
    """
    args = _build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings()
    try:
        if args.command == "ingest" and args.provider == "jolpica":
            return _ingest_jolpica(args, settings)
        if args.command == "ingest" and args.provider == "openf1":
            return _ingest_openf1(args, settings)
        if args.command == "ingest" and args.provider == "jolpica-timing":
            return _ingest_jolpica_timing(args, settings)
        if args.command == "ingest" and args.provider == "telemetry":
            return _ingest_telemetry(args, settings)
        if args.command == "events" and args.events_command == "build":
            return _build_events(args, settings)
        if args.command == "features" and args.features_command == "build":
            return _build_features(args, settings)
        if args.command == "report" and args.report == "features":
            return _report_features(args, settings)
        if args.command == "models" and args.model == "practice":
            if args.model_command == "evaluate":
                return _evaluate_practice(args, settings)
            return _train_practice(args, settings)
        if args.command == "practice" and args.practice_command == "priors":
            return _practice_priors(args, settings)
        if args.command == "models" and args.model == "aux":
            if args.model_command == "evaluate":
                return _evaluate_aux(args, settings)
            return _train_aux(args, settings)
        if args.command == "models" and args.model == "pace":
            if args.model_command == "evaluate":
                return _evaluate_pace(args, settings)
            return _train_pace(args, settings)
        if args.command == "models" and args.model_command == "evaluate":
            return _evaluate_tyre(args, settings)
        if args.command == "models" and args.model_command == "train":
            return _train_tyre(args, settings)
        if args.command == "report" and args.report == "models":
            return _report_models(settings)
        if args.command == "replay":
            return _replay(args, settings)
        if args.command == "report" and args.report == "events":
            return _report_events(args, settings)
        if args.command == "report" and args.report == "telemetry":
            return _report_telemetry(args, settings)
        if args.command == "report" and args.report == "quality":
            return _report_quality(args, settings)
        if args.command == "report" and args.report == "reconciliation":
            if args.season < 2023:
                print("reconciliation needs OpenF1 data: seasons from 2023", file=sys.stderr)
                return 2
            return _report_reconciliation(args, settings)
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    raise AssertionError("unreachable")  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
