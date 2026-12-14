"""OpenF1 telemetry → partitioned Parquet, with a per-session download manifest.

The unit of work is one **session and stream** (``car_data`` or ``location``),
identified by APEX ``session_id``. Nothing is specific to a Grand Prix or season:
sessions are selected by season, event id and session type, and any session whose
OpenF1 timing has been loaded (so its OpenF1 key is in ``ref.source_id_map``) can be
added later without touching the others.

For each session and stream:

1. ``timing.telemetry_manifest`` is read. A ``complete`` entry whose Parquet file
   still matches its SHA-256 is skipped. A damaged or missing file is reported and
   rebuilt from the raw cache.
2. The session span is cut into fixed windows (:mod:`apex.sources.openf1.telemetry`).
   Each window comes from the raw cache if present, otherwise from OpenF1, and is
   validated before it is cached; a truncated or inconsistent response is retried
   and never stored. Progress is written to the manifest after every window, so an
   interrupted run resumes from the cache and repeats no completed download.
3. If any window still fails, the session is ``failed``: no file is written, the
   error is recorded, and the next run retries only what is missing.
4. Otherwise the windows are combined, deduplicated, mapped to APEX driver ids,
   checked, and written atomically as one Parquet file. Validation results and
   completeness are recorded per session in the manifest.
5. For car data, per-lap aggregates are computed into ``timing.lap_telemetry``.

Values are stored exactly as OpenF1 gives them. Out-of-range values, unknown car
numbers, duplicates and missing drivers are counted and reported, never altered or
dropped silently (exact duplicates are dropped and counted; for samples sharing a
driver and timestamp with different values, the first is kept and counted).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, and_, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from apex.core.clock import Clock
from apex.core.memory import peak_memory_bytes
from apex.domain.enums import Provider, SessionType, TelemetryKind
from apex.domain.quality import QualityIssue, Severity
from apex.ingestion.common import CachingFetcher, ResponseValidationError
from apex.ingestion.runs import RunRecorder
from apex.ingestion.telemetry_laps import LAP_COLUMNS, LapAggregateStats, lap_aggregates
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.openf1.client import LIVE_MARGIN, OpenF1Client, OpenF1Error
from apex.sources.openf1.schemas import OSession
from apex.sources.openf1.telemetry import (
    VALUE_FIELDS,
    WINDOW,
    Window,
    frame_schema,
    parse_window,
    plan_windows,
    request_path,
)
from apex.storage import schema
from apex.storage.parquet_store import ParquetIntegrityError, ParquetStore
from apex.storage.raw_store import RawStore
from apex.storage.schema import TelemetryStatus

logger = logging.getLogger(__name__)

PIPELINE = "openf1_telemetry"
PROVIDER = Provider.OPENF1
LICENCE_NOTE = (
    "OpenF1 historical API, CC BY-NC-SA 4.0 (unofficial; checked 2026-12-14). "
    "Personal, non-commercial research use; not redistributed."
)
FORMAT_VERSION = 2
"""Version of the Parquet layout and of the validation and per-lap aggregation
rules; a change rebuilds files, validation and aggregates from the raw cache.
2: throttle/brake value 104 on a stationary car is a sentinel, not out of range."""
SETTLE_TIME = timedelta(hours=24)
"""Responses fetched at least this long after a session ended are final."""
SESSION_LIST_MAX_AGE = timedelta(hours=24)
VALID_RANGES: dict[str, tuple[int, int]] = {
    "speed": (0, 400),
    "rpm": (0, 20000),
    "n_gear": (0, 8),
    "throttle": (0, 100),
}
"""Plausible ranges (inclusive); values outside are kept and reported."""
BRAKE_VALUES = (0, 100)
STATIONARY_SENTINEL = 104
"""OpenF1 gives throttle and brake as 104 while a car stands still with the engine
idle or off (checked on 2024 Bahrain FP1: every one of 127,941 such throttle samples
had speed 0, gear 0, ~250 rpm). With speed 0 it is counted as a sentinel, not as an
out-of-range value; it is stored as given and excluded from per-lap aggregates."""
DRS_KNOWN_CODES = (0, 1, 2, 3, 8, 9, 10, 12, 14)
"""DRS codes OpenF1 documents (2, 3 and 9 with unknown meaning)."""


@dataclass(frozen=True)
class TelemetryConfig:
    """What to load.

    Attributes:
        seasons: Seasons (OpenF1 covers 2023 onwards).
        event_ids: If given, only these events (e.g. ``2024-01``).
        session_types: If given, only these session types (e.g. ``{R}``).
        kinds: Telemetry streams to load.
        refresh: Re-download windows even if cached, and rebuild files.
    """

    seasons: tuple[int, ...]
    event_ids: frozenset[str] | None = None
    session_types: frozenset[SessionType] | None = None
    kinds: tuple[TelemetryKind, ...] = (TelemetryKind.CAR_DATA, TelemetryKind.LOCATION)
    refresh: bool = False


@dataclass
class TelemetrySummary:
    """Outcome of a run."""

    run_id: str
    status: str
    stats: dict[str, int] = field(default_factory=dict)
    issues: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetrySession:
    """A session selected for telemetry, with its OpenF1 key and times."""

    session_id: str
    event_id: str
    season: int
    session_type: SessionType
    session_key: int
    date_start: datetime
    date_end: datetime


def parquet_path(kind: TelemetryKind, session: TelemetrySession) -> str:
    """Relative Parquet path of a session's stream (Hive-style partitions)."""
    return (
        f"telemetry/kind={kind.value}/season={session.season}/"
        f"session_id={session.session_id}/data.parquet"
    )


def _issue(rule: str, severity: Severity, detail: str, **key: Any) -> QualityIssue:
    return QualityIssue(
        entity_type="telemetry", entity_key=key, rule=rule, severity=severity, detail=detail
    )


# ----------------------------------------------------------------- selection


def _schedule(engine: Engine, config: TelemetryConfig, year: int) -> list[dict[str, Any]]:
    s, e, m = schema.session, schema.event, schema.source_id_map
    query = (
        select(s.c.session_id, s.c.event_id, s.c.session_type, m.c.external_id)
        .join(e, e.c.event_id == s.c.event_id)
        .outerjoin(
            m,
            and_(
                m.c.apex_id == s.c.session_id,
                m.c.provider == PROVIDER.value,
                m.c.entity_type == "session",
            ),
        )
        .where(e.c.year == year)
        .order_by(s.c.session_id)
    )
    with engine.connect() as connection:
        rows = [dict(row) for row in connection.execute(query).mappings()]
    return [
        row
        for row in rows
        if (not config.event_ids or row["event_id"] in config.event_ids)
        and (not config.session_types or SessionType(row["session_type"]) in config.session_types)
    ]


def select_sessions(
    engine: Engine,
    client: OpenF1Client,
    recorder: RunRecorder,
    config: TelemetryConfig,
    clock: Clock,
) -> list[TelemetrySession]:
    """Sessions to load: selected, with OpenF1 timing loaded, and finished.

    Sessions without an OpenF1 key (timing not loaded) or not yet over are reported
    and left out.
    """
    selected: list[TelemetrySession] = []
    for year in config.seasons:
        rows = _schedule(engine, config, year)
        if not rows:
            recorder.record_issues(
                [
                    _issue(
                        "no_sessions_selected",
                        Severity.WARNING,
                        "no APEX sessions match the selection",
                        season=year,
                    )
                ]
            )
            continue
        missing = [row["session_id"] for row in rows if row["external_id"] is None]
        if missing:
            recorder.record_issues(
                [
                    _issue(
                        "timing_not_loaded",
                        Severity.WARNING,
                        f"{len(missing)} sessions have no OpenF1 timing; run "
                        f"`apex ingest openf1` first: {', '.join(missing[:12])}",
                        season=year,
                    )
                ]
            )
        keyed = {int(row["external_id"]): row for row in rows if row["external_id"] is not None}
        if not keyed:
            continue
        try:
            records = client.records("sessions", year=year).items
        except (HttpFetchError, OpenF1Error, ResponseValidationError) as exc:
            recorder.record_issues(
                [_issue("fetch_failed", Severity.ERROR, f"session list: {exc}", season=year)]
            )
            continue
        listed: dict[int, OSession] = {}
        for record in records:
            try:
                parsed = OSession.model_validate(record)
            except ValueError:
                continue
            listed[parsed.session_key] = parsed
        for key, row in sorted(keyed.items(), key=lambda item: item[1]["session_id"]):
            osession = listed.get(key)
            if osession is None:
                recorder.record_issues(
                    [
                        _issue(
                            "session_not_listed",
                            Severity.ERROR,
                            f"OpenF1 session {key} is not in OpenF1's session list",
                            session_id=row["session_id"],
                        )
                    ]
                )
                continue
            end = osession.date_end or osession.date_start + timedelta(hours=3)
            if end + LIVE_MARGIN > clock.now():
                recorder.stats["sessions_not_finished"] += 1
                continue
            selected.append(
                TelemetrySession(
                    session_id=row["session_id"],
                    event_id=row["event_id"],
                    season=year,
                    session_type=SessionType(row["session_type"]),
                    session_key=key,
                    date_start=osession.date_start,
                    date_end=end,
                )
            )
    return selected


# ------------------------------------------------------------------ manifest


def _manifest(engine: Engine, session_id: str, kind: TelemetryKind) -> dict[str, Any] | None:
    t = schema.telemetry_manifest
    with engine.connect() as connection:
        row = (
            connection.execute(
                select(t).where(t.c.session_id == session_id, t.c.kind == kind.value)
            )
            .mappings()
            .first()
        )
    return dict(row) if row else None


def _save_manifest(engine: Engine, values: dict[str, Any]) -> None:
    t = schema.telemetry_manifest
    statement = pg_insert(t).values(**values)
    changes = {k: v for k, v in values.items() if k not in ("session_id", "kind", "created_at")}
    changes["updated_at"] = func.now()
    with engine.begin() as connection:
        connection.execute(
            statement.on_conflict_do_update(
                index_elements=[t.c.session_id, t.c.kind], set_=changes
            )
        )


def _update_manifest(engine: Engine, session_id: str, kind: TelemetryKind, **values: Any) -> None:
    t = schema.telemetry_manifest
    with engine.begin() as connection:
        connection.execute(
            update(t)
            .where(t.c.session_id == session_id, t.c.kind == kind.value)
            .values(**values, updated_at=func.now())
        )


# ------------------------------------------------------------------ building


@dataclass
class BuildResult:
    """A validated, combined session frame and what was found on the way."""

    frame: pl.DataFrame
    validation: dict[str, Any]
    issues: list[QualityIssue]


def build_session_frame(
    kind: TelemetryKind,
    session_id: str,
    frames: list[pl.DataFrame],
    drivers: dict[int, str],
) -> BuildResult:
    """Combine window frames into one validated session frame.

    Args:
        kind: Telemetry stream.
        session_id: APEX session id (for issues).
        frames: Parsed windows in time order.
        drivers: Car number → APEX driver id for the session.

    Returns:
        The frame (``driver_id``, ``driver_number``, ``date``, values; sorted by car
        number and time), validation counts and issues.
    """
    key = {"session_id": session_id, "kind": kind.value}
    data = pl.concat(frames, how="vertical") if frames else pl.DataFrame(schema=frame_schema(kind))
    rows_raw = data.height
    data = data.unique(maintain_order=True)
    duplicates = rows_raw - data.height
    before = data.height
    data = data.filter(pl.struct("driver_number", "date").is_first_distinct())
    conflicts = before - data.height
    mapping = pl.DataFrame(
        {"driver_number": list(drivers), "driver_id": list(drivers.values())},
        schema={"driver_number": pl.Int32(), "driver_id": pl.String()},
    )
    data = (
        data.join(mapping, on="driver_number", how="left")
        .select("driver_id", "driver_number", "date", *VALUE_FIELDS[kind])
        .sort("driver_number", "date")
    )
    unmapped = data.filter(pl.col("driver_id").is_null())
    unmapped_numbers = sorted(unmapped["driver_number"].unique().to_list())
    with_data = set(data["driver_id"].drop_nulls().unique().to_list())
    missing = sorted(set(drivers.values()) - with_data)
    out_of_range: dict[str, int] = {}
    sentinels: dict[str, int] = {}
    if kind is TelemetryKind.CAR_DATA:
        stationary = pl.col("speed") == 0
        for column in ("throttle", "brake"):
            is_sentinel = (pl.col(column) == STATIONARY_SENTINEL) & stationary
            if count := data.filter(is_sentinel).height:
                sentinels[column] = count
        for column, (low, high) in VALID_RANGES.items():
            outside = ~pl.col(column).is_between(low, high)
            if column == "throttle":
                outside = outside & ~((pl.col(column) == STATIONARY_SENTINEL) & stationary)
            if count := data.filter(outside).height:
                out_of_range[column] = count
        brake = data.filter(
            pl.col("brake").is_not_null()
            & ~pl.col("brake").is_in(BRAKE_VALUES)
            & ~((pl.col("brake") == STATIONARY_SENTINEL) & stationary)
        )
        if brake.height:
            out_of_range["brake"] = brake.height
        drs = data.filter(pl.col("drs").is_not_null() & ~pl.col("drs").is_in(DRS_KNOWN_CODES))
        if drs.height:
            out_of_range["drs"] = drs.height
    nulls = {
        column: count for column in VALUE_FIELDS[kind] if (count := data[column].null_count())
    }
    validation: dict[str, Any] = {
        "rows_received": rows_raw,
        "duplicates_dropped": duplicates,
        "conflicting_samples_dropped": conflicts,
        "unmapped_rows": unmapped.height,
        "unmapped_car_numbers": unmapped_numbers,
        "drivers_missing": missing,
        "out_of_range": out_of_range,
        "null_values": nulls,
        "stationary_sentinels": sentinels,
    }
    issues: list[QualityIssue] = []
    if data.height == 0:
        issues.append(
            _issue("telemetry_empty", Severity.WARNING, "no samples in any window", **key)
        )
    if duplicates:
        issues.append(
            _issue(
                "telemetry_duplicates",
                Severity.INFO,
                f"{duplicates} identical rows dropped",
                **key,
            )
        )
    if conflicts:
        issues.append(
            _issue(
                "telemetry_conflicting_samples",
                Severity.WARNING,
                f"{conflicts} samples share a car and timestamp with different values; "
                "the first is kept (all remain in the raw cache)",
                **key,
            )
        )
    if unmapped_numbers:
        issues.append(
            _issue(
                "telemetry_unmapped_car_number",
                Severity.WARNING,
                f"{unmapped.height} rows for car numbers not entered in the session "
                f"{unmapped_numbers}; stored with no driver_id",
                **key,
            )
        )
    if missing:
        issues.append(
            _issue(
                "telemetry_driver_missing",
                Severity.WARNING,
                f"no samples for entered drivers: {', '.join(missing)}",
                **key,
            )
        )
    if out_of_range:
        issues.append(
            _issue(
                "telemetry_value_out_of_range",
                Severity.WARNING,
                f"values outside the plausible range (stored as given): {out_of_range}",
                **key,
            )
        )
    return BuildResult(data, validation, issues)


# ------------------------------------------------------------------ pipeline


@dataclass
class _Context:
    engine: Engine
    fetch: CachingFetcher
    store: ParquetStore
    recorder: RunRecorder
    config: TelemetryConfig


def _drivers(engine: Engine, session_id: str) -> dict[int, str]:
    se = schema.session_entry
    with engine.connect() as connection:
        rows = connection.execute(
            select(se.c.car_number, se.c.driver_id).where(se.c.session_id == session_id)
        )
        return {int(row.car_number): str(row.driver_id) for row in rows}


def _laps(engine: Engine, session_id: str) -> pl.DataFrame:
    lap = schema.lap
    with engine.connect() as connection:
        rows = connection.execute(
            select(lap.c.driver_id, lap.c.lap_number, lap.c.start_utc, lap.c.lap_time_s).where(
                lap.c.session_id == session_id
            )
        ).all()
    return pl.DataFrame([tuple(row) for row in rows], schema=LAP_COLUMNS, orient="row")


def _write_lap_telemetry(ctx: _Context, session_id: str, car: pl.DataFrame) -> LapAggregateStats:
    """Recompute a session's per-lap aggregates (derived data, replaced as a whole)."""
    aggregates, stats = lap_aggregates(car, _laps(ctx.engine, session_id))
    rows = [
        {
            **row,
            "session_id": session_id,
            "source_provider": Provider.APEX_DERIVED.value,
            "ingestion_run_id": ctx.recorder.run_id,
        }
        for row in aggregates.to_dicts()
    ]
    table = schema.lap_telemetry
    with ctx.engine.begin() as connection:
        connection.execute(delete(table).where(table.c.session_id == session_id))
        if rows:
            connection.execute(insert(table), rows)
    ctx.recorder.stats["lap_telemetry_rows"] += len(rows)
    return stats


def _has_lap_telemetry(engine: Engine, session_id: str) -> bool:
    t = schema.lap_telemetry
    with engine.connect() as connection:
        return (
            connection.execute(
                select(func.count()).where(t.c.session_id == session_id)
            ).scalar_one()
            > 0
        )


def _lap_stats_json(stats: LapAggregateStats) -> dict[str, int]:
    return {
        "laps": stats.laps,
        "aggregated": stats.aggregated,
        "no_interval": stats.no_interval,
        "no_samples": stats.no_samples,
        "end_from_next_lap": stats.end_from_next_lap,
        "unassigned_samples": stats.unassigned_samples,
    }


def _complete_and_intact(
    ctx: _Context, session: TelemetrySession, kind: TelemetryKind, entry: dict[str, Any]
) -> bool:
    if entry["status"] != TelemetryStatus.COMPLETE.value or ctx.config.refresh:
        return False
    if entry["format_version"] != FORMAT_VERSION:
        ctx.recorder.stats["files_rebuilt_new_format"] += 1
        return False
    try:
        ctx.store.verify(entry["parquet_path"], entry["parquet_sha256"])
    except ParquetIntegrityError as exc:
        ctx.recorder.record_issues(
            [
                _issue(
                    "parquet_integrity",
                    Severity.WARNING,
                    f"{exc}; rebuilding from the raw cache",
                    session_id=session.session_id,
                    kind=kind.value,
                )
            ]
        )
        return False
    return True


def _download(
    ctx: _Context, session: TelemetrySession, kind: TelemetryKind, windows: list[Window]
) -> tuple[list[pl.DataFrame], list[str], int]:
    frames: list[pl.DataFrame] = []
    failures: list[str] = []
    empty = 0
    for window in windows:
        params = window.params(session.session_key)
        try:
            frame = parse_window(kind, params, ctx.fetch(kind.value, params))
        except (HttpFetchError, ResponseValidationError, OpenF1Error, ValueError) as exc:
            failures.append(f"{params['date_from']}: {exc}")
            logger.warning("%s %s window %s failed: %s", session.session_id, kind, params, exc)
        else:
            frames.append(frame)
            empty += frame.height == 0
        _update_manifest(
            ctx.engine,
            session.session_id,
            kind,
            windows_cached=len(frames),
            windows_empty=empty,
            windows_failed=len(failures),
            status=TelemetryStatus.PARTIAL.value,
        )
    return frames, failures, empty


def _load_stream(ctx: _Context, session: TelemetrySession, kind: TelemetryKind) -> None:
    sid = session.session_id
    entry = _manifest(ctx.engine, sid, kind)
    if entry is not None and _complete_and_intact(ctx, session, kind, entry):
        ctx.recorder.stats["streams_skipped_complete"] += 1
        if kind is TelemetryKind.CAR_DATA and not _has_lap_telemetry(ctx.engine, sid):
            stats = _write_lap_telemetry(ctx, sid, ctx.store.read(entry["parquet_path"]))
            validation = {**entry["validation"], "laps": _lap_stats_json(stats)}
            _update_manifest(ctx.engine, sid, kind, validation=validation)
        return

    windows = plan_windows(session.date_start, session.date_end)
    _save_manifest(
        ctx.engine,
        {
            "session_id": sid,
            "kind": kind.value,
            "status": TelemetryStatus.PENDING.value,
            "provider_session_key": session.session_key,
            "span_start_utc": windows[0].start,
            "span_end_utc": windows[-1].end,
            "window_minutes": int(WINDOW.total_seconds() // 60),
            "windows_planned": len(windows),
            "windows_cached": 0,
            "windows_empty": 0,
            "windows_failed": 0,
            "attempts": (entry["attempts"] if entry else 0) + 1,
            "last_error": None,
            "source_provider": PROVIDER.value,
            "ingestion_run_id": ctx.recorder.run_id,
        },
    )
    logger.info("%s %s: %d windows", sid, kind.value, len(windows))
    frames, failures, empty = _download(ctx, session, kind, windows)
    key = {"session_id": sid, "kind": kind.value}
    if failures:
        detail = (
            f"{len(failures)} of {len(windows)} windows failed; no file written. "
            + "; ".join(failures[:3])
        )
        _update_manifest(
            ctx.engine, sid, kind, status=TelemetryStatus.FAILED.value, last_error=detail[:2000]
        )
        ctx.recorder.record_issues(
            [_issue("telemetry_windows_failed", Severity.ERROR, detail, **key)]
        )
        ctx.recorder.stats["streams_failed"] += 1
        return

    drivers = _drivers(ctx.engine, sid)
    built = build_session_frame(kind, sid, frames, drivers)
    del frames
    ctx.recorder.record_issues(built.issues)
    written = ctx.store.write(built.frame, parquet_path(kind, session))
    validation = built.validation
    if kind is TelemetryKind.CAR_DATA:
        validation["laps"] = _lap_stats_json(_write_lap_telemetry(ctx, sid, built.frame))
    dates = built.frame["date"]
    _update_manifest(
        ctx.engine,
        sid,
        kind,
        status=TelemetryStatus.COMPLETE.value,
        windows_cached=len(windows),
        windows_empty=empty,
        windows_failed=0,
        format_version=FORMAT_VERSION,
        parquet_path=written.relative_path,
        parquet_sha256=written.sha256,
        parquet_size_bytes=written.size_bytes,
        row_count=written.row_count,
        driver_count=built.frame["driver_id"].drop_nulls().n_unique(),
        drivers_expected=len(set(drivers.values())),
        first_sample_utc=dates.min() if built.frame.height else None,
        last_sample_utc=dates.max() if built.frame.height else None,
        validation=validation,
        completed_at=func.now(),
        ingestion_run_id=ctx.recorder.run_id,
    )
    ctx.recorder.stats["streams_completed"] += 1
    ctx.recorder.stats[f"{kind.value}_rows"] += written.row_count
    ctx.recorder.stats["parquet_bytes_written"] += written.size_bytes


def ingest_telemetry(
    *,
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    processed_root: Path,
    config: TelemetryConfig,
    clock: Clock,
) -> TelemetrySummary:
    """Load telemetry for the selected sessions.

    Args:
        engine: Database engine (schema current; OpenF1 timing loaded).
        http: Rate-limited HTTP client for OpenF1.
        raw_root: Root of the raw store.
        processed_root: Root of processed Parquet datasets.
        config: Selection and options.
        clock: Clock.

    Returns:
        Run summary.
    """
    params: dict[str, Any] = {
        "seasons": list(config.seasons),
        "kinds": [k.value for k in config.kinds],
        "refresh": config.refresh,
    }
    if config.event_ids:
        params["event_ids"] = sorted(config.event_ids)
    if config.session_types:
        params["session_types"] = sorted(t.value for t in config.session_types)
    session_end: dict[str, datetime] = {}

    def is_fresh(path: str, query: dict[str, str], fetched_at: datetime) -> bool:
        end = session_end.get(query.get("session_key", ""))
        if end is not None and fetched_at >= end + SETTLE_TIME:
            return True
        if path == "sessions" and int(query.get("year", "0")) < clock.now().year:
            return True
        return fetched_at + SESSION_LIST_MAX_AGE > clock.now()

    def validate(path: str, query: dict[str, str], response: Any) -> None:
        if path in {kind.value for kind in TelemetryKind}:
            parse_window(TelemetryKind(path), query, response)

    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        store = RawStore(engine, raw_root)
        sessions_fetch = CachingFetcher(
            http=http,
            store=store,
            recorder=recorder,
            clock=clock,
            provider=PROVIDER,
            licence_note=LICENCE_NOTE,
            is_fresh=is_fresh,
            accept_status=frozenset({404}),
        )
        sessions = select_sessions(engine, OpenF1Client(sessions_fetch), recorder, config, clock)
        ctx = _Context(
            engine=engine,
            fetch=CachingFetcher(
                http=http,
                store=store,
                recorder=recorder,
                clock=clock,
                provider=PROVIDER,
                licence_note=LICENCE_NOTE,
                is_fresh=is_fresh,
                refresh=config.refresh,
                accept_status=frozenset({404}),
                validate=validate,
                compress=True,
                to_request=request_path,
            ),
            store=ParquetStore(processed_root),
            recorder=recorder,
            config=config,
        )
        recorder.stats["sessions_selected"] = len(sessions)
        for session in sessions:
            session_end[str(session.session_key)] = session.date_end
            for kind in config.kinds:
                _load_stream(ctx, session, kind)
                peak = peak_memory_bytes()
                if peak is not None:
                    recorder.stats["peak_memory_mb"] = max(
                        recorder.stats["peak_memory_mb"], peak // (1 << 20)
                    )
    assert recorder.status is not None
    return TelemetrySummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value,
        stats=dict(recorder.stats),
        issues=dict(recorder.issue_counts),
    )


__all__ = [
    "FORMAT_VERSION",
    "PIPELINE",
    "TelemetryConfig",
    "TelemetrySession",
    "TelemetrySummary",
    "build_session_frame",
    "ingest_telemetry",
    "parquet_path",
    "select_sessions",
]
