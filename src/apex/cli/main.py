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
    apex models start evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models start train [--selection-seasons 2023-2024] [--test-seasons 2025]
                            [--no-mlflow]
    apex models response evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models response train [--selection-seasons 2023-2024] [--test-seasons 2025]
                               [--no-mlflow]
    apex models stop-policy evaluate [--selection-seasons 2023-2024] [--test-seasons 2025]
    apex models stop-policy train [--selection-seasons 2023-2024] [--test-seasons 2025]
                                  [--no-mlflow]
    apex simulate race --event 2025-05 [--strategies actual|assumed]
                       [--iterations 2000] [--seed 7] [--deterministic]
                       [--pace-sd-scale 0.25]
    apex simulate evaluate [--train-seasons 2023-2024] [--test-seasons 2025]
    apex strategy windows --event 2025-05 --driver norris [--laps 15-30]
                          [--iterations 500] [--seed 7] [--no-store]
    apex strategy calibrate [--seasons 2023-2024] [--no-mlflow]
    apex strategy backtest [--train-seasons 2023-2024] [--test-seasons 2025]
                           [--iterations 500] [--seed 7] [--limit N] [--output FILE]
    apex strategy optimise --event 2025-05 --driver norris --laps 15-20
                           [--risk-weight 0.0] [--seed 7] [--no-store]
    apex strategy evaluate [--train-seasons 2023-2024] [--test-seasons 2025]
                           [--iterations 500] [--seed 7] [--workers 1]
                           [--forecasts-only] [--output FILE]
    apex report models
    apex models record-hashes
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

from apex import __version__
from apex.cli import ghost_commands, live_commands, replay_commands, season_commands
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
from apex.intelligence.competitor_runs import (
    LapProfiles,
    competitor_context,
    race_profiles,
    store_profiles,
)
from apex.intelligence.rival_eval import evaluate_rivals
from apex.intelligence.stop_versions import compare_gaps, compare_versions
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
from apex.models.registry import (
    format_model_versions,
    model_versions,
    record_companion_hashes,
    train_tyre_model,
)
from apex.models.response import evaluate_response, response_rows
from apex.models.response_registry import ResponseConfig, load_attempts, train_response_model
from apex.models.start_registry import (
    StartConfig,
    evaluate_start_model,
    load_start_data,
    train_start_model,
)
from apex.models.stop_forecast import HORIZONS
from apex.models.stop_policy import evaluate_stop_policy
from apex.models.stop_registry import (
    StopPolicyConfig,
    events_of,
    load_stop_rows,
    train_stop_policy,
)
from apex.models.tyre_training import TyreConfig, evaluate, load_laps
from apex.recommendation.timing_eval import MAX_LOSS, run_timing_evaluation
from apex.simulation.evaluation import SimulationConfig, run_reproduction
from apex.simulation.runs import PACE_SD_SCALE, simulate_event
from apex.sources.http import PoliteHttpClient
from apex.storage.db import assert_schema_current, create_engine_from_settings
from apex.strategy.backtest import BacktestConfig, run_backtest
from apex.strategy.calibration_registry import CalibrationConfig, train_window_calibration
from apex.strategy.decision_eval import DecisionConfig, run_evaluation
from apex.strategy.decision_runs import (
    LapDecision,
    decision_context,
    race_decisions,
    store_decisions,
)
from apex.strategy.optimiser import OptimiserConfig, PlanOption
from apex.strategy.pit_window import OVERCUT, WindowConfig
from apex.strategy.runs import LapWindows, race_windows, store_windows, window_context
from apex.strategy.standings import standings_before
from apex.strategy.team import CarOutcome, TeamConfig
from apex.strategy.team_eval import TeamEvalConfig, run_team_evaluation
from apex.strategy.team_runs import (
    LapTeamDecision,
    race_team_decisions,
    separation_before,
    store_team_decisions,
)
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


def parse_laps(text: str) -> tuple[int, ...]:
    """Parse ``15-30`` or ``12,15-18`` into sorted unique laps (1 or more).

    Raises:
        argparse.ArgumentTypeError: On malformed input.
    """
    laps: set[int] = set()
    try:
        for part in text.split(","):
            first, dash, last = part.strip().partition("-")
            low, high = int(first), int(last if dash else first)
            if low < 1 or high < low:
                raise ValueError(part)
            laps.update(range(low, high + 1))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid laps {text!r}") from exc
    return tuple(sorted(laps))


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
        ("start", "lap-1 positions from the starting grid"),
        ("response", "M04 rival response: does the car ahead cover an undercut?"),
        ("stop-policy", "M05 stop policy: when does a car pit, and for which tyre?"),
    ):
        _add_model_commands(model_kinds.add_parser(kind, help=kind_help))
    model_kinds.add_parser(
        "record-hashes",
        help="record the tree-file hashes of versions registered before they were hashed",
    )
    practice = commands.add_parser("practice", help="practice intelligence")
    practice_commands = practice.add_subparsers(dest="practice_command", required=True)
    priors = practice_commands.add_parser(
        "priors", help="race-day priors of one weekend from the registered practice model"
    )
    priors.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    priors.add_argument("--version", type=int, default=None, help="model version (latest)")
    simulate = commands.add_parser("simulate", help="race simulation")
    simulate_commands = simulate.add_subparsers(dest="simulate_command", required=True)
    race = simulate_commands.add_parser(
        "race", help="simulate one race with the registered models and store the run"
    )
    race.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    race.add_argument(
        "--strategies",
        choices=("actual", "assumed"),
        default="assumed",
        help="actual: the strategies the cars used (known after the race); assumed: the "
        "circuit's most common plan from earlier seasons (default)",
    )
    race.add_argument("--iterations", type=int, default=2000)
    race.add_argument("--seed", type=int, default=7)
    race.add_argument(
        "--deterministic", action="store_true", help="one run with every random draw at its median"
    )
    race.add_argument(
        "--pace-sd-scale",
        type=float,
        default=PACE_SD_SCALE,
        help=f"car-pace spread factor (default {PACE_SD_SCALE}, chosen on 2023-2024)",
    )
    reproduce = simulate_commands.add_parser(
        "evaluate", help="reproduce the test seasons with components fitted on earlier seasons"
    )
    reproduce.add_argument(
        "--train-seasons", type=parse_seasons, default=SimulationConfig.train_seasons
    )
    reproduce.add_argument(
        "--test-seasons", type=parse_seasons, default=SimulationConfig.test_seasons
    )
    reproduce.add_argument("--iterations", type=int, default=2000)
    reproduce.add_argument("--seed", type=int, default=7)
    strategy = commands.add_parser(
        "strategy", help="pit windows (M04), pit decisions (M05) and team decisions (M07)"
    )
    strategy_commands = strategy.add_subparsers(dest="strategy_command", required=True)
    windows = strategy_commands.add_parser(
        "windows", help="undercut and overcut windows of one car, lap by lap, stored"
    )
    windows.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    windows.add_argument("--driver", required=True, help="driver id, e.g. norris")
    windows.add_argument(
        "--laps", type=parse_laps, default=None, help="laps, e.g. 15-30 (default: whole race)"
    )
    windows.add_argument("--iterations", type=int, default=WindowConfig.iterations)
    windows.add_argument("--seed", type=int, default=WindowConfig.seed)
    windows.add_argument("--no-store", action="store_true", help="print only")
    calibrate = strategy_commands.add_parser(
        "calibrate", help="fit and register the correction of undercut probabilities"
    )
    calibrate.add_argument("--seasons", type=parse_seasons, default=CalibrationConfig.seasons)
    calibrate.add_argument("--no-mlflow", action="store_true", help="do not log to MLflow")
    backtest = strategy_commands.add_parser(
        "backtest", help="score the undercut evaluator on real attempts of the test seasons"
    )
    backtest.add_argument(
        "--train-seasons", type=parse_seasons, default=BacktestConfig.train_seasons
    )
    backtest.add_argument(
        "--test-seasons", type=parse_seasons, default=BacktestConfig.test_seasons
    )
    backtest.add_argument("--iterations", type=int, default=BacktestConfig.iterations)
    backtest.add_argument("--seed", type=int, default=BacktestConfig.seed)
    backtest.add_argument("--limit", type=int, default=None, help="score the first N attempts")
    backtest.add_argument(
        "--forecast-plans",
        action="store_true",
        help="experiment: next stops from the stop forecast instead of the usual plan",
    )
    backtest.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    optimise = strategy_commands.add_parser(
        "optimise", help="the best pit decision of one car at the end of each lap, stored"
    )
    optimise.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    optimise.add_argument("--driver", required=True, help="driver id, e.g. norris")
    optimise.add_argument("--laps", type=parse_laps, required=True, help="laps, e.g. 15-20")
    optimise.add_argument(
        "--risk-weight",
        type=float,
        default=OptimiserConfig.risk_weight,
        help="0: best mean outcome (default); 1: best mean of the worst 20%% of outcomes",
    )
    optimise.add_argument("--seed", type=int, default=OptimiserConfig.seed)
    optimise.add_argument("--no-store", action="store_true", help="print only")
    evaluate = strategy_commands.add_parser(
        "evaluate", help="score mid-race forecasts and pit decisions on the test seasons"
    )
    evaluate.add_argument(
        "--train-seasons", type=parse_seasons, default=DecisionConfig.train_seasons
    )
    evaluate.add_argument(
        "--test-seasons", type=parse_seasons, default=DecisionConfig.test_seasons
    )
    evaluate.add_argument("--iterations", type=int, default=DecisionConfig.iterations)
    evaluate.add_argument("--seed", type=int, default=DecisionConfig.seed)
    evaluate.add_argument("--workers", type=int, default=1, help="processes for the decisions")
    evaluate.add_argument("--forecasts-only", action="store_true", help="skip the decisions")
    timing = strategy_commands.add_parser(
        "timing-evaluate",
        help="score deciding when our car crosses the line against waiting for every car",
    )
    timing.add_argument(
        "--train-seasons", type=parse_seasons, default=DecisionConfig.train_seasons
    )
    timing.add_argument("--test-seasons", type=parse_seasons, default=DecisionConfig.test_seasons)
    timing.add_argument("--workers", type=int, default=1, help="processes")
    timing.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    evaluate.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    team = strategy_commands.add_parser(
        "team", help="the best next pit actions of two teammates together, stored"
    )
    team.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    team.add_argument("--team", required=True, help="team id, e.g. mclaren")
    team.add_argument("--laps", type=parse_laps, required=True, help="laps, e.g. 15-20")
    team.add_argument(
        "--driver-limit",
        type=float,
        default=TeamConfig.driver_limit,
        help="points one car may lose for the team (default %(default)s)",
    )
    team.add_argument(
        "--favour", default=None, help="driver id to count more in the team goal (default: none)"
    )
    team.add_argument("--weight", type=float, default=1.5, help="weight of the favoured driver")
    team.add_argument("--seed", type=int, default=OptimiserConfig.seed)
    team.add_argument("--no-store", action="store_true", help="print only")
    team_evaluate = strategy_commands.add_parser(
        "team-evaluate", help="score joint against separate decisions on the test seasons"
    )
    team_evaluate.add_argument(
        "--train-seasons", type=parse_seasons, default=DecisionConfig.train_seasons
    )
    team_evaluate.add_argument(
        "--test-seasons", type=parse_seasons, default=DecisionConfig.test_seasons
    )
    team_evaluate.add_argument("--iterations", type=int, default=DecisionConfig.iterations)
    team_evaluate.add_argument("--seed", type=int, default=DecisionConfig.seed)
    team_evaluate.add_argument("--workers", type=int, default=1, help="processes")
    team_evaluate.add_argument(
        "--output", type=Path, default=None, help="write the report as JSON"
    )
    competitors = commands.add_parser("competitors", help="competitor profiles (M06)")
    competitor_commands = competitors.add_subparsers(dest="competitors_command", required=True)
    show = competitor_commands.add_parser(
        "show", help="what every rival is doing and will probably do next, stored"
    )
    show.add_argument("--event", required=True, help="event id, e.g. 2025-05")
    show.add_argument("--driver", required=True, help="our car, e.g. norris")
    show.add_argument("--laps", type=parse_laps, required=True, help="laps, e.g. 15-20")
    show.add_argument("--no-store", action="store_true", help="print only")
    rivals = competitor_commands.add_parser(
        "evaluate", help="score the forecasts of rivals' stops on the test seasons"
    )
    rivals.add_argument("--train-seasons", type=parse_seasons, default=(2023, 2024))
    rivals.add_argument("--test-seasons", type=parse_seasons, default=(2025,))
    rivals.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    versions = competitor_commands.add_parser(
        "stop-versions", help="choose a stop forecast on 2023-2024 (Milestone 27)"
    )
    versions.add_argument("--output", type=Path, default=None, help="write the report as JSON")
    versions.add_argument(
        "--gaps", action="store_true", help="choose the close-racing terms (Milestone 28)"
    )
    replay = commands.add_parser(
        "replay", help="replay stored events through the race-state engine"
    )
    replay.add_argument("--session", help="session id, e.g. 2024-01-R")
    replay.add_argument(
        "--delay-seed",
        type=int,
        default=None,
        help="also replay with seeded random delivery delays and compare final states",
    )
    replay_commands.add_commands(replay, commands)
    live_commands.add_commands(commands)
    season_commands.add_commands(commands)
    ghost_commands.add_commands(commands)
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


def _response_config(args: argparse.Namespace) -> ResponseConfig:
    selection, test = _seasons(args)
    return ResponseConfig(selection_seasons=selection, test_seasons=test)


def _print_response(report: dict[str, Any]) -> None:
    print(f"chosen {report['chosen']}")
    print("  kind       section   n     log loss  Brier    ECE     predicted  observed")
    for section in ("cv", "forward"):
        for kind, row in report[section].items():
            print(
                f"  {kind:<9}  {section:<8} {row['n']:>4}  {row['log_loss']:.4f}   "
                f"{row['brier']:.4f}  {row['ece']:.4f}  {row['mean_prediction']:.3f}"
                f"      {row['event_rate']:.3f}"
            )


def _evaluate_response(args: argparse.Namespace, settings: Settings) -> int:
    config = _response_config(args)
    rows = response_rows(load_attempts(settings.data_dir, config.seasons))

    def events(seasons: tuple[int, ...]) -> list[str]:
        return sorted(e for e in rows["event_id"].unique().to_list() if int(e[:4]) in seasons)

    _print_response(
        evaluate_response(
            rows, events(config.selection_seasons), events(config.test_seasons), config.folds
        )
    )
    return 0


def _train_response(args: argparse.Namespace, settings: Settings) -> int:
    config = _response_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_response_model(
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
        _print_response(result.report)
    print(f"response v{result.version} {'registered' if result.created else 'unchanged'}")
    return 0


def _stop_policy_config(args: argparse.Namespace) -> StopPolicyConfig:
    selection, test = _seasons(args)
    return StopPolicyConfig(selection_seasons=selection, test_seasons=test)


def _evaluate_stop_policy(args: argparse.Namespace, settings: Settings) -> int:
    config = _stop_policy_config(args)
    rows = load_stop_rows(settings.data_dir, config.seasons)
    _print_response(
        evaluate_stop_policy(
            rows,
            events_of(rows, config.selection_seasons),
            events_of(rows, config.test_seasons),
            config.folds,
        )
    )
    return 0


def _train_stop_policy(args: argparse.Namespace, settings: Settings) -> int:
    config = _stop_policy_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_stop_policy(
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
        _print_response(result.report)
    print(f"stop_policy v{result.version} {'registered' if result.created else 'unchanged'}")
    return 0


def _start_config(args: argparse.Namespace) -> StartConfig:
    selection, test = _seasons(args)
    return StartConfig(selection_seasons=selection, test_seasons=test)


def _print_start(report: dict[str, Any]) -> None:
    print(f"data {report['data']}; chosen {report['chosen']}")
    print("  kind     section   RPS      MAE    MAE top-10 grid  MAE rest  cov80")
    for section in ("cv", "forward"):
        for kind, row in report[section].items():
            print(
                f"  {kind:<7}  {section:<8} {row['rps']:.4f}  {row['mae']:.3f}"
                f"  {row['mae_top10_grid']:.3f}            {row['mae_rest']:.3f}"
                f"     {row['coverage_0.8']:.3f}"
            )


def _evaluate_start(args: argparse.Namespace, settings: Settings) -> int:
    config = _start_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        data = load_start_data(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    _print_start(evaluate_start_model(data, config))
    return 0


def _train_start(args: argparse.Namespace, settings: Settings) -> int:
    config = _start_config(args)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_start_model(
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
        _print_start(result.report)
    print(f"start v{result.version} {'registered' if result.created else 'unchanged'}")
    return 0


def _simulate_race(args: argparse.Namespace, settings: Settings) -> int:
    if args.pace_sd_scale < 0:
        raise ConfigurationError("--pace-sd-scale must not be negative")
    if args.iterations < 1:
        raise ConfigurationError("--iterations must be at least 1")
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        run = simulate_event(
            engine,
            settings.data_dir,
            args.event,
            args.strategies,
            args.iterations,
            args.seed,
            code_version(),
            SystemClock(),
            deterministic=args.deterministic,
            pace_sd_scale=args.pace_sd_scale,
        )
    except LookupError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        engine.dispose()
    setup, result = run.setup, run.result
    print(
        f"\n{setup.event_id} at {setup.circuit_id}: {run.kind.value} scenario"
        f" ({args.strategies} strategies), {setup.laps} laps,"
        f" {result.position.shape[0]} iteration(s), seed {result.seed}"
        f" in {run.seconds:.2f} s"
    )
    print(f"stored as simulation run {run.simulation_run_id} (scenario {run.scenario_id})")
    print("models " + ", ".join(f"{k} {v}" for k, v in run.model_versions.items()))
    print(
        "these are simulated outcomes, not results; the models may have been trained on"
        " seasons that include this race"
    )
    print(f"safety cars per race {result.sc_count.mean():.2f}, VSCs {result.vsc_count.mean():.2f}")
    print("\n  driver          grid  mean pos  10-90%    win    podium  top-10  DNF   stops")
    grid = {c.driver_id: c.grid for c in setup.cars}
    for row in run.summary:
        driver = str(row["driver_id"])
        print(
            f"  {driver:<14}  {grid[driver]:>4}  {float(row['mean_position']):>8.2f}"
            f"  {float(row['p10']):>2.0f}-{float(row['p90']):<2.0f}"
            f"   {float(row['win']):.3f}  {float(row['podium']):.3f}"
            f"   {float(row['top10']):.3f}   {float(row['dnf']):.3f}"
            f" {float(row['mean_stops']):.2f}"
        )
    return 0


def _print_reproduction(report: dict[str, Any]) -> None:
    print(f"\nraces {len(report['races'])}; skipped {report['skipped'] or 'none'}")
    spread = report.get("spread_selection", {})
    if spread:
        print(f"car-pace spread factor {spread['chosen']} (chosen across the training seasons)")
        for scale, row in spread.get("scores", {}).items():
            print(
                f"  {scale:<5} RPS {row['rps']:.4f}  cov50 {row['coverage_0.5']:.3f}"
                f"  cov80 {row['coverage_0.8']:.3f}"
            )
    print("  setting   RPS      MAE    rank   cov50  cov80  Brier win  podium  top-10")
    for name, row in report["settings"].items():
        print(
            f"  {name:<8}  {row['rps']:.4f}  {row['mae']:.3f}  {row['rank_corr']:.3f}"
            f"  {row['coverage_0.5']:.3f}  {row['coverage_0.8']:.3f}"
            f"  {row['brier_win']:.4f}     {row['brier_podium']:.4f}  {row['brier_top10']:.4f}"
        )
    sc = report.get("safety_car", {})
    if sc:
        print(
            f"\nneutralisation: P(any SC/VSC) simulated {sc['mean_p_any']:.3f}, observed"
            f" {sc['observed_any']:.3f}; SC per race {sc['mean_sc_per_race']:.2f} vs"
            f" {sc['observed_sc_per_race']:.2f}; VSC {sc['mean_vsc_per_race']:.2f} vs"
            f" {sc['observed_vsc_per_race']:.2f}; Brier {sc['brier_any']:.4f}"
            f" (training rate {sc['brier_any_training_rate']:.4f})"
        )
    times = report.get("race_time", {})
    if times:
        print(
            f"winner race time: median error {times['median_error_s']} s,"
            f" median absolute error {times['median_abs_error_s']} s"
        )
    bench = report.get("benchmark")
    if bench:
        print(
            f"benchmark: {bench['iterations']} iterations x {bench['cars']} cars x"
            f" {bench['laps']} laps in {bench['seconds']} s"
        )


def _simulate_evaluate(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    config = SimulationConfig(
        train_seasons=tuple(args.train_seasons),
        test_seasons=tuple(args.test_seasons),
        pit_seasons=tuple(range(2018, min(args.test_seasons))),
        iterations=args.iterations,
        seed=args.seed,
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report = run_reproduction(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    _print_reproduction(report)
    return 0


def _print_windows(found: list[LapWindows]) -> None:
    for lap in found:
        if lap.skipped:
            print(f"lap {lap.snapshot.lap}: skipped ({lap.skipped})")
            continue
        if not lap.windows:
            print(f"lap {lap.snapshot.lap}: no car ahead within range")
        for w in lap.windows:
            best = w.best
            head = (
                f"lap {w.lap} {w.kind:<8} vs {w.rival:<15} gap {w.gap_s:4.1f}s  "
                f"rival plan {_fmt(w.rival_plan_lap, 'd') if w.rival_plan_lap else '-':>3}  "
            )
            if best is None:
                top = max(w.options, key=lambda o: o.p_gain, default=None)
                tail = "no window" + (
                    f" (best P {top.p_gain:.2f} on lap {top.lap})" if top else ""
                )
                print(head + tail)
                continue
            print(
                head + f"window {w.earliest}-{w.latest}, strongest {w.strongest}: "
                f"P(gain) {best.p_gain:.2f}, gain {best.expected_gain_s:+.1f}s, "
                f"traffic {best.traffic_risk:.2f}"
                + (
                    f", P(cover) {best.response_probability:.2f}"
                    if best.response_probability is not None
                    else ""
                )
            )


def _strategy_windows(args: argparse.Namespace, settings: Settings) -> int:
    config = WindowConfig(iterations=args.iterations, seed=args.seed)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        try:
            ctx = window_context(engine, settings.data_dir, int(args.event[:4]))
            found = race_windows(
                ctx,
                settings.data_dir,
                args.event,
                args.driver,
                args.laps,
                config,
                log=lambda m: None,
            )
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        _print_windows(found)
        if any(w.kind == OVERCUT for lap in found for w in lap.windows):
            print("overcut probabilities are raw simulated values (never backtested)")
        print(f"models: {ctx.versions}")
        if not args.no_store:
            stored = store_windows(
                engine, args.event, found, ctx, config, code_version(), SystemClock()
            )
            print(f"stored {stored} windows in strategy.pit_window")
    finally:
        engine.dispose()
    return 0


def _print_backtest(report: dict[str, Any]) -> None:
    print(f"attempts {report['attempts']}, success rate {report['success_rate']:.3f}")
    print("  predictor            log loss  Brier   ECE (noise floor)  P>=0.5: n  mean P  real")
    for name in (
        "evaluator_known",
        "evaluator_predicted",
        "evaluator_calibrated",
        "predicted_response_known",
        "gap_logistic",
        "rate",
    ):
        row = report[name]
        conf = row["confident"]
        tail = (
            f"{conf['n']:>4}  {conf['mean_prediction']:.3f}   {conf['observed']:.3f}"
            if conf["n"]
            else "   0"
        )
        print(
            f"  {name:<20} {row['log_loss']:.4f}   {row['brier']:.4f}  {row['ece']:.4f}"
            f" ({row['ece_floor']:.4f})      {tail}"
        )
    for setting, row in report["gap_change"].items():
        if row["n"]:
            print(
                f"  gap change ({setting}): MAE {row['mae_s']:.2f}s, bias {row['bias_s']:+.2f}s"
                f", n {row['n']}"
            )
    print(f"  response model on these attempts: log loss {report['response']['log_loss']:.4f}")
    print(f"  benchmark: {report['benchmark']}")
    for name, row in report["targets"].items():
        print(f"  target {name:<35} {'met' if row['met'] else 'MISSED'}  {row['value']}")
    if report["skipped"]:
        print(f"  skipped {len(report['skipped'])}: {report['skipped'][:3]}")


def _strategy_calibrate(args: argparse.Namespace, settings: Settings) -> int:
    config = CalibrationConfig(seasons=tuple(args.seasons))
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        result = train_window_calibration(
            engine,
            settings.data_dir,
            config,
            code_version(),
            SystemClock(),
            use_mlflow=not args.no_mlflow,
        )
    finally:
        engine.dispose()
    print("held-out seasons pooled")
    print("  predictor      n     log loss  Brier   ECE (noise floor)")
    for name, row in result.report["pooled"].items():
        print(
            f"  {name:<13} {row['n']:>4}  {row['log_loss']:.4f}    {row['brier']:.4f}"
            f"  {row['ece']:.4f} ({row['ece_floor']:.4f})"
        )
    print(f"coefficients {[round(c, 3) for c in result.model.coef]}")
    state = "registered" if result.created else "unchanged"
    print(f"window_calibration v{result.version} {state}")
    return 0


def _strategy_backtest(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    config = BacktestConfig(
        train_seasons=tuple(args.train_seasons),
        test_seasons=tuple(args.test_seasons),
        iterations=args.iterations,
        seed=args.seed,
        limit=args.limit,
        forecast_plans=args.forecast_plans,
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report, scored = run_backtest(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    _print_backtest(report)
    if args.output is not None:
        args.output.write_text(
            json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        scored.write_parquet(args.output.with_suffix(".parquet"))
        print(f"report written to {args.output} (scored attempts: .parquet)")
    return 0


def _plan_text(option: PlanOption | CarOutcome) -> str:
    if not option.plan:
        return "no further stop"
    return ", ".join(f"lap {lap} {compound}" for lap, compound in option.plan)


def _print_decision(found: LapDecision) -> None:
    decision = found.decision
    if decision is None:
        print(f"lap {found.lap}: no decision ({found.skipped})")
        return
    print(f"lap {found.lap}, P{decision.position}: {decision.action}")
    print(f"  situation: {', '.join(decision.context) or 'nothing special'}")
    print("  plan                          points  finish (10-90%)   P(gain) P(lose)  vs best")
    for option in decision.options:
        gap = "best" if option is decision.chosen else f"{option.gap_to_best:+.2f}"
        tie = " (tie)" if option.tie and option is not decision.chosen else ""
        print(
            f"  {_plan_text(option):<28}  {option.points:6.2f}  P{option.position:<4.1f}"
            f" ({option.p10:.0f}-{option.p90:.0f})".ljust(60)
            + f"{option.p_gain:.2f}    {option.p_lose:.2f}    {gap}{tie}"
        )
    flips = [c.name for c in decision.sensitivity if c.flips]
    print(f"  would change the choice: {', '.join(flips) or 'none of the tested assumptions'}")
    for note in found.notes:
        print(f"  note: {note}")


def _strategy_optimise(args: argparse.Namespace, settings: Settings) -> int:
    if not 0.0 <= args.risk_weight <= 1.0:
        raise ConfigurationError("--risk-weight must be between 0 and 1")
    config = OptimiserConfig(risk_weight=args.risk_weight, seed=args.seed)
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        try:
            ctx = decision_context(engine, settings.data_dir, int(args.event[:4]))
            found = race_decisions(
                ctx,
                settings.data_dir,
                args.event,
                args.driver,
                args.laps,
                config,
                log=lambda m: None,
            )
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for lap in found:
            _print_decision(lap)
        print("predictions of a model, not observed outcomes; dry racing only")
        print(f"models: {ctx.versions}")
        if not args.no_store:
            stored = store_decisions(
                engine, args.event, found, ctx, config, code_version(), SystemClock()
            )
            print(f"stored {stored} decisions in strategy.strategy_evaluation")
    finally:
        engine.dispose()
    return 0


def _print_team(found: LapTeamDecision) -> None:
    decision = found.decision
    if decision is None:
        print(f"lap {found.lap}: no team decision ({found.skipped})")
        return
    chosen = decision.chosen
    verdict = "coordinate" if decision.coordinated else "no gain from coordinating"
    print(f"lap {found.lap}: {chosen.kind} ({verdict})")
    for car, place in zip(chosen.cars, decision.positions, strict=True):
        print(
            f"  {car.driver_id:<14} P{place:<2} {car.action:<26} {car.points:5.2f} points,"
            f" own cost or gain {car.change:+.2f}"
        )
    print("  pairs compared                                          team points  gain")
    for option in decision.options:
        plans = " | ".join(_plan_text(car) for car in option.cars)
        notes = [
            text
            for text, true in (
                ("separate decisions", option.separate),
                ("over the driver limit", not option.allowed),
            )
            if true
        ]
        print(
            f"  {plans:<55} {option.points:6.2f}  {option.gain:+.2f} ±{option.gain_se:.2f}"
            f"  {', '.join(notes)}"
        )
    if decision.sensitivity:
        lost = [name for name, gain in decision.sensitivity if gain <= 0]
        print(f"  gain gone under: {', '.join(lost) or 'none of the tested assumptions'}")


def _strategy_team(args: argparse.Namespace, settings: Settings) -> int:
    if args.driver_limit < 0:
        raise ConfigurationError("--driver-limit must not be negative")
    if args.weight <= 0:
        raise ConfigurationError("--weight must be positive")
    config = TeamConfig(
        optimiser=OptimiserConfig(seed=args.seed),
        driver_limit=args.driver_limit,
        weights={args.favour: args.weight} if args.favour else {},
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        try:
            ctx = decision_context(engine, settings.data_dir, int(args.event[:4]))
            separation = separation_before(engine, settings.data_dir, ctx)
            standings = standings_before(engine, args.event)
            found = race_team_decisions(
                ctx, settings.data_dir, args.event, args.team, args.laps, separation, config
            )
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        drivers = next((f.decision.drivers for f in found if f.decision is not None), ())
        if args.favour and drivers and args.favour not in drivers:
            print(f"error: {args.favour} does not drive for {args.team}", file=sys.stderr)
            return 1
        table = standings.to_dict(drivers, args.team)
        rows = {args.team: table["team"], **table["drivers"]}
        places = [
            f"{name} P{row['place']} ({row['points']:g})"
            if row["place"] is not None
            else f"{name} no points yet"
            for name, row in rows.items()
        ]
        print(f"championship before the race: {', '.join(places)}")
        for lap in found:
            _print_team(lap)
        print(f"a second teammate leaves the pits at least {separation:g} s after the first")
        print("predictions of a model, not observed outcomes; dry racing only, no team orders")
        print(f"models: {ctx.versions}")
        if not args.no_store:
            stored = store_team_decisions(
                engine,
                args.event,
                args.team,
                found,
                ctx.versions,
                ctx.window.seasons,
                separation,
                standings,
                config,
                code_version(),
                SystemClock(),
            )
            print(f"stored {stored} decisions in strategy.team_evaluation")
    finally:
        engine.dispose()
    return 0


def _strategy_team_evaluate(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    config = TeamEvalConfig(
        DecisionConfig(
            train_seasons=tuple(args.train_seasons),
            test_seasons=tuple(args.test_seasons),
            iterations=args.iterations,
            seed=args.seed,
            workers=args.workers,
        )
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report, scores = run_team_evaluation(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    table = report["decisions"]
    print(f"double stops: {report['double_stop']}")
    print(
        f"{table['decisions']} team decisions in {table['races']} races,"
        f" {table['coordinated']} coordinated (HYPOTHETICAL)"
    )
    for name, row in table.items():
        if isinstance(row, dict):
            low, high = row["interval90"]
            print(
                f"  joint - separate, {name:<23} {row['points']:+.3f} team points"
                f" [{low:+.3f}, {high:+.3f}], n {row['n']}"
            )
    for name, row in report["targets"].items():
        state = "met" if row["met"] else "MISSED"
        print(f"  target {name:<20} {state:<7} {row['value']} (reference {row['reference']})")
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        scores.write_parquet(args.output.with_suffix(".parquet"))
        print(f"report written to {args.output} (scores: .parquet)")
    return 0


def _print_evaluation(report: dict[str, Any]) -> None:
    print("mid-race forecasts: mean position error")
    print("  distance  running order  stop policy  usual plans  real stops (oracle)")
    for fraction, row in report["forecasts"].items():
        print(
            f"  {float(fraction):>7.0%}   {row['mae_order']:.3f}          {row['mae_policy']:.3f}"
            f"        {row['mae_usual']:.3f}        {row['mae_known']:.3f}"
        )
    decisions = report["decisions"]
    if decisions:
        print(f"decisions: {decisions['decisions']} in {decisions['races']} races (HYPOTHETICAL)")
        for kind in ("all", "scheduled", "neutral"):
            for name, row in decisions.get(kind, {}).items():
                low, high = row["interval90"]
                print(
                    f"  {kind:<9} {name:<16} {row['points']:+.3f} points"
                    f" [{low:+.3f}, {high:+.3f}], {row['places']:+.2f} places, n {row['n']}"
                )
        print(f"  stable under changed assumptions: {decisions['stable_share']:.1%}")
        print(f"  replay world against the results: {decisions['replay_world']}")
    for name, row in report["targets"].items():
        state = "met" if row["met"] else "MISSED"
        print(f"  target {name:<22} {state:<7} {row['value']} (reference {row['reference']})")
    if report["skipped"]:
        print(f"  skipped {len(report['skipped'])}: {report['skipped'][:5]}")


def _print_profiles(lap: LapProfiles) -> None:
    if lap.skipped is not None:
        print(f"lap {lap.lap}: no profiles ({lap.skipped})")
        return

    def number(value: float | None, pattern: str) -> str:
        return "-" if value is None else format(value, pattern)

    print(f"lap {lap.lap}")
    print(
        "  facts                                             | inferred                     "
        " | predicted"
    )
    print(
        "  pos car                 gap  tyre(age)  stops     | pace/lap  air          alarm "
        " | stop in 5  next stop      tyre    we/it undercut"
    )
    for x in lap.profiles:
        f, i, q = x.facts, x.inferences, x.predictions
        tyre = max(q.next_tyre, key=lambda c: q.next_tyre[c]) if q.next_tyre else "-"
        span = "-" if q.next_stop_range is None else "{}-{}".format(*q.next_stop_range)
        after = f"{number(q.next_stop_lap, 'd')} ({span})"
        print(
            f"  P{f.position:<3}{x.driver_id:<17}{number(f.gap_to_focus_s, '+.1f'):>7}"
            f"  {f.compound or 'unknown':<7}({number(f.tyre_age, 'd'):>2})"
            f" {number(f.stops, 'd'):>3} {'pit' if f.in_pit_lane else '   '}"
            f"  | {number(i.pace_vs_focus_s, '+.2f'):>6}    {i.situation.air or 'unknown':<11}"
            f"  {number(i.pace_alarm_lap, 'd'):>5}"
            f"  | {q.stop_within[5]:>8.0%}  {after:<13}  {tyre:<6}"
            f"  {number(q.we_undercut, '.0%'):>4} / {number(q.it_undercuts, '.0%')}"
        )
        for penalty in f.penalties:
            seconds = "" if penalty.seconds is None else f"{penalty.seconds} s "
            served = {True: "served", False: "not served yet", None: "served or not: unknown"}
            print(
                f"       fact: {seconds}{penalty.kind} penalty, {penalty.reason}"
                f" ({served[penalty.served]})"
            )
        if i.situation.attacking:
            print(f"       inferred: battle with {i.situation.attacking} ahead")


def _competitors_show(args: argparse.Namespace, settings: Settings) -> int:
    config = WindowConfig()
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        try:
            ctx = competitor_context(
                engine, settings.data_dir, int(args.event[:4]), log=lambda m: None
            )
            found = race_profiles(
                ctx, engine, settings.data_dir, args.event, args.driver, args.laps, config
            )
        except LookupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for lap in found:
            _print_profiles(lap)
        print("pace: s/lap against our car on equal tyres; negative is faster")
        print("not known for any car: fuel load, engine mode, tyre sets left")
        print(f"models: {ctx.versions}")
        if not args.no_store:
            stored = store_profiles(
                engine, args.event, found, ctx, config, code_version(), SystemClock()
            )
            print(f"stored {stored} profiles in strategy.competitor_profile")
    finally:
        engine.dispose()
    return 0


def _competitors_stop_versions(args: argparse.Namespace, settings: Settings) -> int:
    report = (compare_gaps if args.gaps else compare_versions)(settings.data_dir)
    print(json.dumps(report, indent=2))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


def _competitors_evaluate(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report, scores = evaluate_rivals(
            engine, settings.data_dir, args.train_seasons, args.test_seasons
        )
    finally:
        engine.dispose()
    table = report["scores"]
    print(f"{table['car_laps']} forecasts in {table['races']} races")
    print("  within  real    average rate     stop model       with this race   (log loss, ECE)")
    for horizon in HORIZONS:
        row = table[f"within_{horizon}"]
        cells = "  ".join(
            f"{row[k]['log_loss']:.4f} {row[k]['ece']:.4f}" for k in ("rate", "policy", "updated")
        )
        print(f"  {horizon:>4}    {row['observed']:.3f}   {cells}")
    print(f"  next stop lap: {table['next_stop']}")
    print(f"  next tyre: {table['next_tyre']}")
    for name, row in report["targets"].items():
        state = "met" if row["met"] else "MISSED"
        print(f"  target {name:<20} {state:<7} {row['value']} (reference {row['reference']})")
    if args.output is not None:
        args.output.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        scores.write_parquet(args.output.with_suffix(".parquet"))
        print(f"report written to {args.output} (forecasts: .parquet)")
    return 0


def _strategy_timing(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    config = DecisionConfig(
        train_seasons=tuple(args.train_seasons),
        test_seasons=tuple(args.test_seasons),
        workers=args.workers,
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report, scores = run_timing_evaluation(engine, settings.data_dir, config)
    finally:
        engine.dispose()
    low, high = report["interval90"]
    print(report["label"])
    print(
        f"{report['decisions']} decisions in {report['races']} races; waiting for every car takes"
        f" {report['waited_s_median']:.0f} s (median)"
    )
    print(
        f"deciding on time: {report['points']:+.3f} points per decision"
        f" [{low:+.3f}, {high:+.3f}], same next lap {report['same_next_lap']:.1%}"
    )
    print(
        f"without recalculating between laps: {report['points_at_line_only']:+.3f}"
        f" ({report['recalculated']} decisions were recalculated)"
    )
    print(f"target (at most {MAX_LOSS} worse): {'met' if report['target_met'] else 'missed'}")
    if args.output is not None:
        args.output.write_text(
            json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        scores.write_parquet(args.output.with_suffix(".parquet"))
        print(f"report written to {args.output} (scores: .parquet)")
    return 0


def _strategy_evaluate(args: argparse.Namespace, settings: Settings) -> int:
    if set(args.train_seasons) & set(args.test_seasons):
        raise ConfigurationError("training and test seasons overlap")
    config = DecisionConfig(
        train_seasons=tuple(args.train_seasons),
        test_seasons=tuple(args.test_seasons),
        iterations=args.iterations,
        seed=args.seed,
        workers=args.workers,
    )
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        report, forecasts, decisions = run_evaluation(
            engine, settings.data_dir, config, decisions=not args.forecasts_only
        )
    finally:
        engine.dispose()
    _print_evaluation(report)
    if args.output is not None:
        args.output.write_text(
            json.dumps(report, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8"
        )
        forecasts.write_parquet(args.output.with_suffix(".forecasts.parquet"))
        if decisions.height:
            decisions.write_parquet(args.output.with_suffix(".decisions.parquet"))
        print(f"report written to {args.output} (scores: .parquet)")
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


def _record_model_hashes(settings: Settings) -> int:
    engine = create_engine_from_settings(settings)
    try:
        assert_schema_current(engine)
        filled = record_companion_hashes(engine, settings.data_dir)
    finally:
        engine.dispose()
    for name, version, hashes in filled:
        files = ", ".join(f"{file} {digest[:12]}" for file, digest in sorted(hashes.items()))
        print(f"{name} v{version}: recorded {files}")
    print(f"{len(filled)} version(s) recorded; the files were taken as they are now")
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
        if args.command == "models" and args.model == "record-hashes":
            return _record_model_hashes(settings)
        if args.command == "models" and args.model == "practice":
            if args.model_command == "evaluate":
                return _evaluate_practice(args, settings)
            return _train_practice(args, settings)
        if args.command == "models" and args.model == "response":
            if args.model_command == "evaluate":
                return _evaluate_response(args, settings)
            return _train_response(args, settings)
        if args.command == "models" and args.model == "stop-policy":
            if args.model_command == "evaluate":
                return _evaluate_stop_policy(args, settings)
            return _train_stop_policy(args, settings)
        if args.command == "models" and args.model == "start":
            if args.model_command == "evaluate":
                return _evaluate_start(args, settings)
            return _train_start(args, settings)
        if args.command == "strategy" and args.strategy_command == "windows":
            return _strategy_windows(args, settings)
        if args.command == "strategy" and args.strategy_command == "calibrate":
            return _strategy_calibrate(args, settings)
        if args.command == "strategy" and args.strategy_command == "optimise":
            return _strategy_optimise(args, settings)
        if args.command == "strategy" and args.strategy_command == "timing-evaluate":
            return _strategy_timing(args, settings)
        if args.command == "strategy" and args.strategy_command == "evaluate":
            return _strategy_evaluate(args, settings)
        if args.command == "strategy" and args.strategy_command == "team":
            return _strategy_team(args, settings)
        if args.command == "strategy" and args.strategy_command == "team-evaluate":
            return _strategy_team_evaluate(args, settings)
        if args.command == "strategy" and args.strategy_command == "backtest":
            return _strategy_backtest(args, settings)
        if args.command == "competitors" and args.competitors_command == "show":
            return _competitors_show(args, settings)
        if args.command == "competitors" and args.competitors_command == "stop-versions":
            return _competitors_stop_versions(args, settings)
        if args.command == "competitors":
            return _competitors_evaluate(args, settings)
        if args.command == "simulate" and args.simulate_command == "race":
            return _simulate_race(args, settings)
        if args.command == "simulate" and args.simulate_command == "evaluate":
            return _simulate_evaluate(args, settings)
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
        if args.command == "live":
            return live_commands.run(args, settings)
        if args.command == "season":
            return season_commands.run(args, settings)
        if args.command == "ghost":
            return ghost_commands.run(args, settings)
        if args.command == "replay" and args.replay == "run":
            return replay_commands.run(args, settings)
        if args.command == "replay":
            if args.session is None:
                print("replay needs --session, or the run command", file=sys.stderr)
                return 2
            return _replay(args, settings)
        if args.command == "recommend" and args.recommend == "show":
            return replay_commands.show(args, settings)
        if args.command == "recommend" and args.recommend == "audit":
            return replay_commands.audit(args, settings)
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
