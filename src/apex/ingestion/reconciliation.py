"""Compare Jolpica with the stored OpenF1 timing data (seasons from 2023, decision F4).

Jolpica's results, race laps and pit stops are fetched (normally from cache),
translated exactly as the Jolpica timing pipeline does, and compared with the rows
OpenF1 loaded. Nothing is written to the timing tables: every difference becomes a
``source_discrepancy`` quality issue (one per session and aspect, with examples)
and the per-session summary is returned for the report.

Conflict rules (decision F5): OpenF1 is the stored source for laps, pit stops and
results from 2023, Jolpica before; start times follow the precedence rule in
:func:`apex.ingestion.openf1_timing.start_is_corroborated`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select

from apex.core.clock import Clock
from apex.domain.enums import SessionLifecycle, SessionType
from apex.domain.quality import QualityIssue, Severity
from apex.domain.timezones import CircuitTimezones
from apex.ingestion.common import KeyedRows
from apex.ingestion.jolpica_reference import IngestSummary
from apex.ingestion.jolpica_timing import (
    OPENF1_FIRST_YEAR,
    PROVIDER,
    EventInfo,
    EventTiming,
    JolpicaTimingConfig,
    build_event_rows,
    fetch_event,
    fetch_season_results,
    load_driver_map,
    load_events,
    make_fetcher,
)
from apex.ingestion.runs import RunRecorder
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.jolpica.client import JolpicaClient, JolpicaPagingError
from apex.storage import schema

logger = logging.getLogger(__name__)

PIPELINE = "jolpica_reconciliation"
LAP_TIME_TOLERANCE_S = 0.001
PIT_LANE_TOLERANCE_S = 0.5
PIT_TIME_TOLERANCE = timedelta(seconds=60)
EXAMPLES = 3


@dataclass
class SessionComparison:
    """Differences found for one session. Counts are of drivers, laps or stops."""

    session_id: str
    compared: dict[str, int] = field(default_factory=dict)
    differences: dict[str, int] = field(default_factory=dict)
    examples: dict[str, list[str]] = field(default_factory=dict)

    def note(self, aspect: str, example: str) -> None:
        """Count one difference and keep the first few examples."""
        self.differences[aspect] = self.differences.get(aspect, 0) + 1
        if len(self.examples.setdefault(aspect, [])) < EXAMPLES:
            self.examples[aspect].append(example)


def _stored(engine: Engine, table_name: str, session_ids: Iterable[str]) -> list[dict[str, Any]]:
    table = getattr(schema, table_name)
    with engine.connect() as connection:
        rows = connection.execute(
            select(table).where(
                table.c.session_id.in_(list(session_ids)),
                table.c.source_provider != PROVIDER.value,
            )
        ).mappings()
        return [dict(row) for row in rows]


def _by_session(rows: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(str(row["session_id"]), []).append(row)
    return out


def _differs(a: Any, b: Any, tolerance: float = 0.0) -> bool:
    if a is None or b is None:
        return False
    if isinstance(a, float) or isinstance(b, float):
        return bool(abs(float(a) - float(b)) > tolerance)
    return bool(a != b)


def compare_results(
    comparison: SessionComparison,
    jolpica: list[dict[str, Any]],
    openf1: list[dict[str, Any]],
) -> None:
    """Compare classification rows driver by driver."""
    j = {row["driver_id"]: row for row in jolpica}
    o = {row["driver_id"]: row for row in openf1}
    comparison.compared["result_drivers"] = len(j.keys() | o.keys())
    for driver in sorted(j.keys() - o.keys()):
        comparison.note("result_only_jolpica", driver)
    for driver in sorted(o.keys() - j.keys()):
        comparison.note("result_only_openf1", driver)
    for driver in sorted(j.keys() & o.keys()):
        a, b = j[driver], o[driver]
        for column, tolerance in (
            ("position", 0.0),
            ("number_of_laps", 0.0),
            ("points", 0.0),
            ("dnf", 0.0),
            ("dsq", 0.0),
            ("q1_s", LAP_TIME_TOLERANCE_S),
            ("q2_s", LAP_TIME_TOLERANCE_S),
            ("q3_s", LAP_TIME_TOLERANCE_S),
        ):
            if _differs(a.get(column), b.get(column), tolerance):
                comparison.note(
                    f"result_{column}",
                    f"{driver}: jolpica {a.get(column)} vs openf1 {b.get(column)}",
                )


def compare_laps(
    comparison: SessionComparison,
    jolpica: list[dict[str, Any]],
    openf1: list[dict[str, Any]],
) -> None:
    """Compare laps by (driver, lap number)."""
    j = {(row["driver_id"], row["lap_number"]): row for row in jolpica}
    o = {(row["driver_id"], row["lap_number"]): row for row in openf1}
    comparison.compared["laps"] = len(j.keys() | o.keys())
    for key in sorted(j.keys() - o.keys()):
        comparison.note("lap_only_jolpica", f"{key[0]} lap {key[1]}")
    for key in sorted(o.keys() - j.keys()):
        comparison.note("lap_only_openf1", f"{key[0]} lap {key[1]}")
    for key in sorted(j.keys() & o.keys()):
        a, b = j[key]["lap_time_s"], o[key]["lap_time_s"]
        if (a is None) != (b is None):
            comparison.note("lap_time_missing", f"{key[0]} lap {key[1]}: jolpica {a}, openf1 {b}")
        elif _differs(a, b, LAP_TIME_TOLERANCE_S):
            comparison.note("lap_time", f"{key[0]} lap {key[1]}: jolpica {a} vs openf1 {b}")


def compare_pit_stops(
    comparison: SessionComparison,
    jolpica: list[dict[str, Any]],
    openf1: list[dict[str, Any]],
) -> None:
    """Compare pit stops by (driver, lap): lane time and UTC time."""
    j = {(row["driver_id"], row["lap_number"]): row for row in jolpica}
    o = {(row["driver_id"], row["lap_number"]): row for row in openf1}
    comparison.compared["pit_stops"] = len(j.keys() | o.keys())
    for key in sorted(j.keys() - o.keys()):
        comparison.note("pit_only_jolpica", f"{key[0]} lap {key[1]}")
    for key in sorted(o.keys() - j.keys()):
        comparison.note("pit_only_openf1", f"{key[0]} lap {key[1]}")
    for key in sorted(j.keys() & o.keys()):
        a, b = j[key], o[key]
        if _differs(a["lane_s"], b["lane_s"], PIT_LANE_TOLERANCE_S):
            comparison.note(
                "pit_lane_time", f"{key[0]} lap {key[1]}: jolpica {a['lane_s']} vs {b['lane_s']}"
            )
        if abs(a["time_utc"] - b["time_utc"]) > PIT_TIME_TOLERANCE:
            comparison.note(
                "pit_time_utc",
                f"{key[0]} lap {key[1]}: jolpica {a['time_utc'].isoformat()} vs "
                f"{b['time_utc'].isoformat()}",
            )


def compare_event(
    event: EventInfo,
    tables: dict[str, KeyedRows],
    stored: dict[str, dict[str, list[dict[str, Any]]]],
) -> list[SessionComparison]:
    """Compare one event's Jolpica rows with the stored OpenF1 rows."""
    jolpica = {name: _by_session(rows.rows.values()) for name, rows in tables.items()}
    comparisons = []
    for kind in (SessionType.Q, SessionType.S, SessionType.R):
        session = event.sessions.get(kind)
        if session is None:
            continue
        session_id = session[0]
        j_results = jolpica["session_result"].get(session_id, [])
        if not j_results:
            continue
        comparison = SessionComparison(session_id)
        o_results = stored["session_result"].get(session_id, [])
        if not o_results:
            comparison.note("session_missing_in_openf1", "no OpenF1 results stored")
        compare_results(comparison, j_results, o_results)
        if kind is SessionType.R:
            compare_laps(
                comparison,
                jolpica["lap"].get(session_id, []),
                stored["lap"].get(session_id, []),
            )
            compare_pit_stops(
                comparison,
                jolpica["pit_stop"].get(session_id, []),
                stored["pit_stop"].get(session_id, []),
            )
        comparisons.append(comparison)
    return comparisons


def _issues(comparison: SessionComparison) -> list[QualityIssue]:
    return [
        QualityIssue(
            entity_type="session",
            entity_key={"session_id": comparison.session_id, "aspect": aspect},
            rule="source_discrepancy",
            severity=Severity.WARNING,
            detail=f"{count} differences between Jolpica and OpenF1 ({aspect}); e.g. "
            + "; ".join(comparison.examples.get(aspect, [])),
        )
        for aspect, count in sorted(comparison.differences.items())
    ]


@dataclass
class ReconciliationOutcome:
    """Run summary plus the per-session comparisons."""

    summary: IngestSummary
    comparisons: list[SessionComparison]


def reconcile_season(
    *,
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    year: int,
    clock: Clock,
    timezones: CircuitTimezones,
    refresh: bool = False,
) -> ReconciliationOutcome:
    """Compare Jolpica with stored OpenF1 timing for one season.

    Args:
        engine: Database engine.
        http: Rate-limited HTTP client for Jolpica.
        raw_root: Root directory of the raw store.
        year: Season (from :data:`OPENF1_FIRST_YEAR`).
        clock: Clock.
        timezones: Curated circuit time zones.
        refresh: Ignore the cache.

    Returns:
        The run summary and per-session comparisons.

    Raises:
        ValueError: If ``year`` is before OpenF1's coverage.
    """
    if year < OPENF1_FIRST_YEAR:
        raise ValueError(f"OpenF1 timing starts in {OPENF1_FIRST_YEAR}; nothing to reconcile")
    config = JolpicaTimingConfig(seasons=(year,), refresh=refresh)
    comparisons: list[SessionComparison] = []
    with RunRecorder(engine, PIPELINE, {"season": year, "refresh": refresh}, clock) as recorder:
        client = JolpicaClient(make_fetcher(engine, http, raw_root, recorder, clock, config))
        drivers = load_driver_map(engine)
        try:
            results = fetch_season_results(client, year)
        except (HttpFetchError, JolpicaPagingError) as exc:
            recorder.record_issues(
                [
                    QualityIssue(
                        entity_type="season",
                        entity_key={"season": year},
                        rule="fetch_failed",
                        severity=Severity.ERROR,
                        detail=f"season results not loaded: {exc}",
                    )
                ]
            )
            results = None
        for event in load_events(engine, year) if results else ():
            event_results = results.for_event(event.round) if results else {}
            race = event.sessions.get(SessionType.R)
            if not any(event_results.values()):
                continue
            timing = EventTiming()
            if (
                race is not None
                and race[1] == SessionLifecycle.COMPLETED.value
                and event_results.get(SessionType.R)
            ):
                try:
                    timing = fetch_event(client, year, event.round)
                except (HttpFetchError, JolpicaPagingError) as exc:
                    recorder.record_issues(
                        [
                            QualityIssue(
                                entity_type="event",
                                entity_key={"event_id": event.event_id},
                                rule="fetch_failed",
                                severity=Severity.ERROR,
                                detail=f"laps and pit stops not compared: {exc}",
                            )
                        ]
                    )
                    continue
            tables, issues = build_event_rows(event, event_results, timing, drivers, timezones)
            recorder.record_issues(i for i in issues if i.severity is not Severity.INFO)
            session_ids = [sid for sid, _ in event.sessions.values()]
            stored = {
                name: _by_session(_stored(engine, name, session_ids))
                for name in ("session_result", "lap", "pit_stop")
            }
            for comparison in compare_event(event, tables, stored):
                comparisons.append(comparison)
                recorder.record_issues(_issues(comparison))
                for name, count in comparison.compared.items():
                    recorder.stats[f"{name}_compared"] += count
                for aspect, count in comparison.differences.items():
                    recorder.stats[f"diff_{aspect}"] += count
            recorder.stats["events_compared"] += 1
    assert recorder.status is not None
    summary = IngestSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value,
        stats=dict(recorder.stats),
        issues=dict(recorder.issue_counts),
    )
    return ReconciliationOutcome(summary, comparisons)


ASPECT_COLUMNS = (
    ("results", ("result_",)),
    ("laps", ("lap_",)),
    ("pits", ("pit_",)),
)


def format_reconciliation(year: int, comparisons: list[SessionComparison]) -> str:
    """Render the reconciliation report as plain text."""
    header = (
        f"{'session':<14}{'drivers':>8}{'laps':>7}{'pits':>6}"
        f"{'diff:res':>10}{'laps':>7}{'pits':>7}  details"
    )
    lines = [f"Jolpica vs OpenF1, season {year}", header, "-" * len(header)]
    totals: dict[str, int] = {}
    for c in comparisons:
        groups = []
        for _, prefixes in ASPECT_COLUMNS:
            groups.append(sum(n for a, n in c.differences.items() if a.startswith(prefixes)))
        details = ", ".join(f"{a} {n}" for a, n in sorted(c.differences.items())) or "agree"
        for aspect, n in c.differences.items():
            totals[aspect] = totals.get(aspect, 0) + n
        lines.append(
            f"{c.session_id:<14}{c.compared.get('result_drivers', 0):>8}"
            f"{c.compared.get('laps', 0):>7}{c.compared.get('pit_stops', 0):>6}"
            f"{groups[0]:>10}{groups[1]:>7}{groups[2]:>7}  {details}"
        )
    agree = sum(1 for c in comparisons if not c.differences)
    lines.append(f"{len(comparisons)} sessions compared, {agree} agree fully")
    if totals:
        lines.append("Totals: " + ", ".join(f"{a} {n}" for a, n in sorted(totals.items())))
    return "\n".join(lines)
