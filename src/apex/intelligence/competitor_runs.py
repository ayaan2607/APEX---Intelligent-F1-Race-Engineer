"""Competitor profiles of a race with the registered models (decision C5).

For each lap the race is rebuilt as it stood at the end of that lap, only from what was
known then, and every other running car gets a profile. Profiles are stored in
``strategy.competitor_profile`` with the model versions, assumptions and the cutoff time of
their inputs.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, insert

from apex.core.clock import Clock
from apex.domain.events import EventEnvelope
from apex.features.store import scan_lap_features
from apex.intelligence.competitors import (
    CompetitorProfile,
    build_profiles,
    pace_alarms,
    penalties_known,
)
from apex.models.anomaly import AnomalyDetector
from apex.models.pace_registry import load_detector, load_pace_laps, load_pace_model
from apex.models.pace_training import PacePredictor
from apex.models.stop_forecast import RACE_K, NeutralRates, StopForecaster
from apex.models.stop_registry import NAME as STOP_POLICY
from apex.models.stop_registry import load_stop_policy, load_stop_rows
from apex.simulation.snapshot import RaceSnapshot, snapshot_from_features
from apex.storage.repositories.event_log import load_session_events
from apex.storage.schema import competitor_profile
from apex.strategy.pit_window import WindowConfig
from apex.strategy.runs import WindowContext, evaluator_at, total_laps, window_context

Log = Callable[[str], None]
PROFILE_VERSION = 2


@dataclass
class CompetitorContext:
    """The models one race's profiles use."""

    window: WindowContext
    forecaster: StopForecaster
    pace_model: PacePredictor
    detector: AnomalyDetector
    versions: dict[str, str]


def competitor_context(
    engine: Engine, data_dir: Path, season: int, log: Log = print
) -> CompetitorContext:
    """The window models, plus the registered pace model and anomaly detector.

    Raises:
        LookupError: when a needed model is not registered.
        ValueError: when the registered detector belongs to another pace model.
    """
    policy, policy_version = load_stop_policy(engine, data_dir)
    window = window_context(engine, data_dir, season, log)
    rates = NeutralRates.fit(load_stop_rows(data_dir, window.seasons))
    detector = load_detector(engine, data_dir)
    pace_model = load_pace_model(engine, data_dir, detector.pace_version)
    versions = {
        **window.versions,
        STOP_POLICY: f"v{policy_version}",
        "neutral_rates": f"fitted on {min(window.seasons)}-{max(window.seasons)}",
        "pace": f"v{pace_model.version}",
        "anomaly": f"v{detector.version}",
    }
    return CompetitorContext(window, StopForecaster(policy, rates), pace_model, detector, versions)


@dataclass
class LapProfiles:
    """The profiles at the end of one lap, or why there are none."""

    lap: int
    profiles: list[CompetitorProfile] = field(default_factory=list)
    snapshot: RaceSnapshot | None = None
    skipped: str | None = None


@dataclass(frozen=True)
class Rivals:
    """The profiles of a moment, and every car's latest unusual pace loss (lap)."""

    profiles: list[CompetitorProfile] = field(default_factory=list)
    pace_alarms: dict[str, int] = field(default_factory=dict)


def profiles_at(
    ctx: CompetitorContext,
    snapshot: RaceSnapshot,
    rows: pl.DataFrame,
    pace_laps: pl.DataFrame,
    events: Sequence[EventEnvelope],
    focus: str,
    config: WindowConfig,
    undercuts_for: Collection[str] | None = None,
) -> list[CompetitorProfile]:
    """Profiles from a race state (shared with replay and live mode)."""
    arguments = (ctx, snapshot, rows, pace_laps, events, focus, config, undercuts_for)
    return rivals_at(*arguments).profiles


def rivals_at(
    ctx: CompetitorContext,
    snapshot: RaceSnapshot,
    rows: pl.DataFrame,
    pace_laps: pl.DataFrame,
    events: Sequence[EventEnvelope],
    focus: str,
    config: WindowConfig,
    undercuts_for: Collection[str] | None = None,
    overcuts: bool = False,
) -> Rivals:
    """:func:`profiles_at` with the pace losses, and overcut windows if asked for."""
    laps = pace_laps.filter(pl.col("lap") <= snapshot.lap)
    season = int(snapshot.session_id[:4])
    evaluator = None
    if snapshot.track_status == "green":  # pit windows are evaluated under green only
        evaluator = evaluator_at(ctx.window, snapshot, laps, config)
    scored = ctx.pace_model.calibrated.score(laps) if laps.height else laps
    alarms = pace_alarms(ctx.detector, scored, snapshot.lap)
    profiles = build_profiles(
        snapshot,
        rows,
        laps,
        focus,
        ctx.forecaster,
        ctx.window.pace,
        penalties=penalties_known(events, snapshot.cutoff_utc, season)
        if events and snapshot.cutoff_utc is not None
        else None,
        alarms=alarms,
        evaluator=evaluator,
        undercuts_for=undercuts_for,
        overcuts=overcuts,
    )
    return Rivals(profiles, alarms)


def race_profiles(
    ctx: CompetitorContext,
    engine: Engine,
    data_dir: Path,
    event_id: str,
    focus: str,
    laps: Sequence[int],
    config: WindowConfig,
) -> list[LapProfiles]:
    """Profiles at the end of each lap."""
    season, session = int(event_id[:4]), f"{event_id}-R"
    rows = (
        scan_lap_features(data_dir / "processed", (season,))
        .filter(pl.col("session_id") == session)
        .collect()
    )
    if rows.is_empty():
        raise LookupError(f"no feature rows for {session}")
    total = total_laps(ctx.window, event_id, str(rows["circuit_id"][0]))
    pace_laps, _ = load_pace_laps(data_dir / "processed", (season,))
    pace_laps = pace_laps.filter(pl.col("session_id") == session)
    with engine.connect() as connection:
        events = load_session_events(connection, session)
    out = []
    for lap in laps:
        now = rows.filter(pl.col("lap") == lap + 1)
        if now["compound"].is_in(["intermediate", "wet"]).any():
            out.append(LapProfiles(lap, skipped="cars on wet-weather tyres: dry races only"))
            continue
        try:
            snapshot = snapshot_from_features(rows, lap, total)
            if snapshot.track_status == "red":
                out.append(LapProfiles(lap, skipped="red flag: the race is stopped"))
                continue
            found = profiles_at(ctx, snapshot, rows, pace_laps, events, focus, config)
        except LookupError as error:
            out.append(LapProfiles(lap, skipped=str(error)))
            continue
        out.append(LapProfiles(lap, found, snapshot))
    return out


def store_profiles(
    engine: Engine,
    event_id: str,
    found: Sequence[LapProfiles],
    ctx: CompetitorContext,
    config: WindowConfig,
    code_version: str,
    clock: Clock,
) -> int:
    """Insert every profile; return how many were stored."""
    now = clock.now()
    rows: list[dict[str, Any]] = []
    for lap in found:
        snapshot = lap.snapshot
        if snapshot is None or snapshot.cutoff_utc is None:
            continue
        for profile in lap.profiles:
            plain = profile.to_dict()
            rows.append(
                {
                    "competitor_profile_id": uuid.uuid4(),
                    "event_id": event_id,
                    "lap": profile.lap,
                    "focus_driver_id": profile.focus,
                    "driver_id": profile.driver_id,
                    "position": profile.facts.position,
                    "track_status": snapshot.track_status,
                    "p_stop_5": profile.predictions.stop_within[5],
                    "next_stop_lap": profile.predictions.next_stop_lap,
                    **{k: plain[k] for k in ("facts", "inferences", "predictions", "unknown")},
                    "model_versions": ctx.versions,
                    "assumptions": {
                        "profile_version": PROFILE_VERSION,
                        "window_config": asdict(config),
                        "race_offset_k": RACE_K,
                        "calibration_seasons": list(ctx.window.seasons),
                        "models_may_include_event": True,
                        "dry_only": True,
                        "notes": list(snapshot.notes),
                    },
                    "cutoff_utc": snapshot.cutoff_utc,
                    "code_version": code_version,
                    "created_at": now,
                }
            )
    if rows:
        with engine.begin() as connection:
            connection.execute(insert(competitor_profile), rows)
    return len(rows)


__all__ = [
    "PROFILE_VERSION",
    "CompetitorContext",
    "LapProfiles",
    "Rivals",
    "competitor_context",
    "profiles_at",
    "race_profiles",
    "rivals_at",
    "store_profiles",
]
