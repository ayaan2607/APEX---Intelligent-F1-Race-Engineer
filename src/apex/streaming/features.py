"""Build the as-of feature sets from the stored event log (research mode).

For each selected session with stored events this replays the events through the
race-state engine (:func:`apex.features.laps.lap_rows`), checks a sample of rows
against their definition (a fresh replay of only the events available at each
row's cutoff), and writes one Parquet file per session under
``<processed>/features/<set>/v<version>/season=<YYYY>/session_id=<id>/data.parquet``,
indexed in ``ml.feature_file``.

A session is rebuilt only when its events, the feature-set version or the file
changed (or with ``refresh``). Files are byte-identical when rebuilt from the same
events. The feature-set definition (column names, roles and types) is registered
in ``ml.feature_set``; changing it without bumping the version is refused.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import Engine, delete, insert, select

from apex.core.clock import Clock
from apex.domain.enums import SessionType
from apex.domain.quality import QualityIssue, Severity
from apex.features import laps
from apex.features.laps import COLUMNS, LeakageError, Role, SessionContext, columns_with
from apex.ingestion.runs import RunRecorder, code_version
from apex.storage import schema
from apex.storage.parquet_store import ParquetIntegrityError, ParquetStore
from apex.storage.repositories.event_log import events_sha256, load_session_events
from apex.streaming.replay import load_entry_list

logger = logging.getLogger(__name__)

PIPELINE = "features"
DEFAULT_SESSION_TYPES = frozenset({SessionType.R, SessionType.S})
VERIFY_SAMPLE = 3
"""Rows per session re-derived from a truncated replay during every build."""

_DTYPES: dict[str, Any] = {
    "Int64": pl.Int64,
    "Float64": pl.Float64,
    "String": pl.String,
    "Boolean": pl.Boolean,
    "Datetime": pl.Datetime("us", "UTC"),
    "List(String)": pl.List(pl.String),
}
SCHEMA = pl.Schema({c.name: _DTYPES[c.dtype] for c in COLUMNS})
_CHECKED = (*columns_with(Role.KEY), *columns_with(Role.META), *columns_with(Role.FEATURE))


class FeatureDefinitionError(RuntimeError):
    """A registered feature-set version has a different definition."""


@dataclass(frozen=True)
class FeatureBuildConfig:
    """Which sessions to build.

    Attributes:
        seasons: Seasons.
        event_ids: Restrict to these events (``None`` = all).
        session_types: Session types (default race and sprint).
        refresh: Rebuild even unchanged sessions.
        verify_sample: Rows per session checked against a truncated replay.
    """

    seasons: tuple[int, ...]
    event_ids: frozenset[str] | None = None
    session_types: frozenset[SessionType] = DEFAULT_SESSION_TYPES
    refresh: bool = False
    verify_sample: int = VERIFY_SAMPLE


@dataclass(frozen=True)
class FeatureBuildSummary:
    """Outcome of a run."""

    run_id: str
    status: str
    stats: dict[str, int]
    issues: dict[str, int] = field(default_factory=dict)


def definition() -> dict[str, Any]:
    """The registered definition of the lap feature set."""
    return {
        "columns": [
            {"name": c.name, "role": c.role.value, "dtype": c.dtype, "description": c.description}
            for c in COLUMNS
        ],
        "recent_laps": laps.RECENT_LAPS,
    }


def definition_sha256() -> str:
    """Hash of :func:`definition`."""
    content = json.dumps(definition(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def relative_path(season: int, session_id: str) -> str:
    """Path of a session's file under the processed root."""
    return (
        f"features/{laps.FEATURE_SET}/v{laps.VERSION}/season={season}/"
        f"session_id={session_id}/data.parquet"
    )


def to_frame(rows: list[dict[str, Any]]) -> pl.DataFrame:
    """Rows as a frame with the declared column types, sorted by driver and lap."""
    frame = pl.DataFrame(rows, schema=SCHEMA, orient="row") if rows else SCHEMA.to_frame()
    return frame.sort("driver_id", "lap")


def _register(engine: Engine, clock: Clock) -> None:
    fs = schema.feature_set
    digest = definition_sha256()
    with engine.begin() as connection:
        stored: str | None = connection.execute(
            select(fs.c.definition_sha256).where(
                fs.c.feature_set == laps.FEATURE_SET, fs.c.version == laps.VERSION
            )
        ).scalar_one_or_none()
        if stored is None:
            connection.execute(
                insert(fs).values(
                    feature_set=laps.FEATURE_SET,
                    version=laps.VERSION,
                    description=(laps.__doc__ or "").strip().splitlines()[0],
                    columns=definition(),
                    definition_sha256=digest,
                    created_at=clock.now(),
                )
            )
        elif stored != digest:
            raise FeatureDefinitionError(
                f"{laps.FEATURE_SET} v{laps.VERSION} is registered with a different "
                "definition; bump laps.VERSION when columns change"
            )


def _sessions(engine: Engine, config: FeatureBuildConfig) -> list[tuple[str, int, str, str]]:
    """(session_id, season, circuit_id, session_type) of selected sessions with events."""
    m, s, e = schema.event_log_session, schema.session, schema.event
    query = (
        select(s.c.session_id, e.c.year, e.c.circuit_id, s.c.session_type)
        .join(m, m.c.session_id == s.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .where(
            e.c.year.in_(config.seasons),
            s.c.session_type.in_(sorted(t.value for t in config.session_types)),
        )
        .order_by(s.c.session_id)
    )
    if config.event_ids is not None:
        query = query.where(s.c.event_id.in_(sorted(config.event_ids)))
    with engine.connect() as connection:
        return [(r[0], r[1], r[2], r[3]) for r in connection.execute(query).all()]


def _issue(rule: str, severity: Severity, detail: str, session_id: str) -> QualityIssue:
    return QualityIssue(
        entity_type="feature_file",
        entity_key={"feature_set": laps.FEATURE_SET, "session_id": session_id},
        rule=rule,
        severity=severity,
        detail=detail,
    )


def verify_rows(
    rows: list[dict[str, Any]],
    events: list[Any],
    entry_list: list[str],
    context: SessionContext,
    sample: int,
) -> int:
    """Re-derive evenly spaced rows from truncated replays and compare.

    Args:
        rows: Built rows.
        events: The session's events.
        entry_list: Entered drivers.
        context: Session facts.
        sample: Rows to check.

    Returns:
        Rows checked.

    Raises:
        LeakageError: If a row differs from its definition.
    """
    if not rows or sample <= 0:
        return 0
    step = max(1, len(rows) // sample)
    checked = rows[step // 2 :: step][:sample]
    for row in checked:
        reference = laps.features_as_of(
            events, entry_list, context, row["driver_id"], row["lap"], row["cutoff_utc"]
        )
        differing = sorted(c for c in _CHECKED if reference[c] != row[c])
        if differing:
            raise LeakageError(
                f"{context.session_id} {row['driver_id']} lap {row['lap']}: "
                f"{differing} differ from a replay truncated at the cutoff"
            )
    return len(checked)


def feature_file_lines(engine: Engine, season: int) -> list[dict[str, Any]]:
    """Index rows of the lap feature set for a season."""
    ff = schema.feature_file
    query = (
        select(ff)
        .where(
            ff.c.feature_set == laps.FEATURE_SET,
            ff.c.version == laps.VERSION,
            ff.c.session_id.like(f"{season}-%"),
        )
        .order_by(ff.c.session_id)
    )
    with engine.connect() as connection:
        return [dict(r) for r in connection.execute(query).mappings()]


def format_feature_files(season: int, lines: list[dict[str, Any]]) -> str:
    """Format :func:`feature_file_lines` as a text table."""
    name = f"{laps.FEATURE_SET} v{laps.VERSION}"
    if not lines:
        return f"no {name} features built for {season}"
    out = [f"features {name} {season}", f"{'session':<14}{'rows':>7}{'checks':>8}  findings"]
    for line in lines:
        findings = ", ".join(f"{k}={v}" for k, v in line["findings"].items()) or "-"
        counts = f"{line['row_count']:>7}{line['leakage_checks']:>8}"
        out.append(f"{line['session_id']:<14}{counts}  {findings}")
    total = sum(line["row_count"] for line in lines)
    out.append(f"{len(lines)} sessions, {total} rows")
    return "\n".join(out)


def build_features(
    engine: Engine, processed_root: Path, config: FeatureBuildConfig, clock: Clock
) -> FeatureBuildSummary:
    """Build the lap feature set for the selected sessions.

    Args:
        engine: Database engine (schema current, events generated).
        processed_root: Root of processed datasets.
        config: Selection and options.
        clock: Clock.

    Returns:
        Run summary.
    """
    params: dict[str, Any] = {
        "feature_set": laps.FEATURE_SET,
        "version": laps.VERSION,
        "seasons": list(config.seasons),
        "session_types": sorted(t.value for t in config.session_types),
        "refresh": config.refresh,
    }
    if config.event_ids:
        params["event_ids"] = sorted(config.event_ids)
    store = ParquetStore(processed_root)
    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        _register(engine, clock)
        sessions = _sessions(engine, config)
        recorder.stats["sessions_selected"] = len(sessions)
        if not sessions:
            recorder.record_issues(
                [_issue("no_sessions_selected", Severity.WARNING, "no session with events", "")]
            )
        for session_id, season, circuit_id, session_type in sessions:
            _build_session(
                engine,
                store,
                recorder,
                clock,
                config,
                SessionContext(session_id, season, circuit_id, session_type),
            )
        stats = dict(recorder.stats)
    return FeatureBuildSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value if recorder.status else "unknown",
        stats=stats,
        issues=dict(recorder.issue_counts),
    )


def _build_session(
    engine: Engine,
    store: ParquetStore,
    recorder: RunRecorder,
    clock: Clock,
    config: FeatureBuildConfig,
    context: SessionContext,
) -> None:
    ff = schema.feature_file
    session_id = context.session_id
    key = (
        ff.c.feature_set == laps.FEATURE_SET,
        ff.c.version == laps.VERSION,
        ff.c.session_id == session_id,
    )
    with engine.connect() as connection:
        events = load_session_events(connection, session_id)
        teams: dict[str, str] = dict(
            connection.execute(
                select(schema.session_entry.c.driver_id, schema.session_entry.c.team_id).where(
                    schema.session_entry.c.session_id == session_id
                )
            ).all()
        )
        existing = connection.execute(select(ff).where(*key)).mappings().first()
    digest = events_sha256(events)
    if existing is not None and existing["events_sha256"] == digest and not config.refresh:
        try:
            store.verify(existing["relative_path"], existing["sha256"])
        except ParquetIntegrityError as error:
            recorder.record_issues(
                [_issue("feature_file_integrity", Severity.WARNING, str(error), session_id)]
            )
        else:
            recorder.stats["sessions_unchanged"] += 1
            return
    context = SessionContext(
        session_id, context.season, context.circuit_id, context.session_type, teams
    )
    entry_list = load_entry_list(engine, session_id)
    try:
        built = laps.lap_rows(events, entry_list, context)
        checked = verify_rows(built.rows, events, entry_list, context, config.verify_sample)
    except LeakageError as error:
        recorder.stats["sessions_failed"] += 1
        recorder.record_issues([_issue("feature_leakage", Severity.ERROR, str(error), session_id)])
        return
    written = store.write(to_frame(built.rows), relative_path(context.season, session_id))
    with engine.begin() as connection:
        connection.execute(delete(ff).where(*key))
        connection.execute(
            insert(ff).values(
                feature_set=laps.FEATURE_SET,
                version=laps.VERSION,
                session_id=session_id,
                events_sha256=digest,
                relative_path=written.relative_path,
                sha256=written.sha256,
                size_bytes=written.size_bytes,
                row_count=written.row_count,
                findings=dict(sorted(built.findings.items())),
                leakage_checks=checked,
                code_version=code_version(),
                ingestion_run_id=recorder.run_id,
                built_at=clock.now(),
            )
        )
    recorder.stats["sessions_built"] += 1
    recorder.stats["rows_written"] += written.row_count
    recorder.stats["leakage_checks"] += checked
    for name, count in built.findings.items():
        recorder.stats[f"finding_{name}"] += count
    logger.info("%s: %d rows", session_id, written.row_count)


__all__ = [
    "DEFAULT_SESSION_TYPES",
    "PIPELINE",
    "SCHEMA",
    "VERIFY_SAMPLE",
    "FeatureBuildConfig",
    "FeatureBuildSummary",
    "FeatureDefinitionError",
    "build_features",
    "definition",
    "definition_sha256",
    "feature_file_lines",
    "format_feature_files",
    "relative_path",
    "to_frame",
    "verify_rows",
]
