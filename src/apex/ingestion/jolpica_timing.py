"""Jolpica race timing ingestion (seasons before OpenF1's coverage, decision F1).

For each event: race, sprint and qualifying results (season-level result pages,
already cached by the reference pipeline), race laps (driver, end-of-lap position,
lap time) and pit stops (lap, stop number, local time, pit-lane time). Rows are
written to the ``timing`` tables with ``source_provider = jolpica``, one
transaction per event.

One source per session: seasons from :data:`OPENF1_FIRST_YEAR` are OpenF1's, so
this pipeline refuses them (use the reconciliation report), and it never writes
into a session that already holds another provider's rows.

The pieces that read and translate an event (:func:`fetch_event`,
:func:`build_event_rows`) are shared with :mod:`apex.ingestion.reconciliation`.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Engine, select

from apex.core.clock import Clock
from apex.domain.enums import Provider, SessionLifecycle, SessionType
from apex.domain.identifiers import make_event_id
from apex.domain.quality import QualityIssue, Severity
from apex.domain.timezones import CircuitTimezones
from apex.ingestion.common import (
    CachingFetcher,
    KeyedRows,
    change_issues,
    count_stale_rows,
    invalid_record_issue,
    model_row,
    validate_records,
)
from apex.ingestion.jolpica_reference import LICENCE_NOTE, IngestSummary
from apex.ingestion.runs import RunRecorder
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.jolpica.client import JolpicaClient, JolpicaPagingError
from apex.sources.jolpica.schemas import (
    JLap,
    JLapTiming,
    JPitStop,
    JQualifyingResult,
    JResult,
)
from apex.sources.jolpica.timing import (
    to_lap,
    to_pit_stop,
    to_qualifying_result,
    to_race_result,
)
from apex.storage import schema
from apex.storage.raw_store import RawStore
from apex.storage.repositories.reference import upsert_rows

logger = logging.getLogger(__name__)

PIPELINE = "jolpica_timing"
PROVIDER = Provider.JOLPICA
OPENF1_FIRST_YEAR = 2023
"""From this season OpenF1 is the stored timing source (decision F1)."""

TABLES = ("session_result", "lap", "pit_stop")
RESULT_ENDPOINTS: tuple[tuple[str, str, SessionType], ...] = (
    ("results.json", "Results", SessionType.R),
    ("sprint.json", "SprintResults", SessionType.S),
    ("qualifying.json", "QualifyingResults", SessionType.Q),
)
_SEASON_PATH = re.compile(r"^(\d{4})/")
_KEYS = ("season", "round", "driverId", "number", "lap", "stop")


@dataclass(frozen=True)
class JolpicaTimingConfig:
    """What to ingest.

    Attributes:
        seasons: Seasons to load (each before :data:`OPENF1_FIRST_YEAR`).
        events: Only these event IDs (all events of the seasons when ``None``).
        refresh: Ignore the cache.
        current_season_max_age: Cache lifetime for the current season.
    """

    seasons: tuple[int, ...]
    events: tuple[str, ...] | None = None
    refresh: bool = False
    current_season_max_age: timedelta = timedelta(hours=24)


@dataclass(frozen=True)
class EventInfo:
    """An APEX event and its sessions, as stored."""

    event_id: str
    year: int
    round: int
    circuit_id: str
    race_start_utc: datetime | None
    sessions: dict[SessionType, tuple[str, str]] = field(default_factory=dict)
    """Session type → (session_id, lifecycle)."""


def load_events(engine: Engine, year: int) -> list[EventInfo]:
    """Return the season's events with their sessions."""
    e, s = schema.event, schema.session
    with engine.connect() as connection:
        events = connection.execute(
            select(e.c.event_id, e.c.year, e.c.round, e.c.circuit_id, e.c.race_start_utc)
            .where(e.c.year == year)
            .order_by(e.c.round)
        ).all()
        sessions = connection.execute(
            select(s.c.event_id, s.c.session_type, s.c.session_id, s.c.lifecycle)
            .join(e, e.c.event_id == s.c.event_id)
            .where(e.c.year == year)
        ).all()
    by_event: dict[str, dict[SessionType, tuple[str, str]]] = {}
    for row in sessions:
        by_event.setdefault(str(row.event_id), {})[SessionType(str(row.session_type))] = (
            str(row.session_id),
            str(row.lifecycle),
        )
    return [
        EventInfo(
            event_id=str(row.event_id),
            year=int(str(row.year)),
            round=int(str(row.round)),
            circuit_id=str(row.circuit_id),
            race_start_utc=row.race_start_utc
            if isinstance(row.race_start_utc, datetime)
            else None,
            sessions=by_event.get(str(row.event_id), {}),
        )
        for row in events
    ]


def load_driver_map(engine: Engine) -> dict[str, str]:
    """Return Jolpica ``driverId`` → APEX driver ID, as registered by the reference run."""
    m = schema.source_id_map
    with engine.connect() as connection:
        rows = connection.execute(
            select(m.c.external_id, m.c.apex_id).where(
                m.c.provider == PROVIDER.value, m.c.entity_type == "driver"
            )
        ).all()
    return {str(external): str(apex) for external, apex in rows}


@dataclass
class SeasonResults:
    """Season-level result rows: session type → round → rows."""

    rows: dict[SessionType, dict[int, list[dict[str, Any]]]] = field(default_factory=dict)

    def for_event(self, round_number: int) -> dict[SessionType, list[dict[str, Any]]]:
        """Result rows of one round, by session type."""
        return {kind: rounds.get(round_number, []) for kind, rounds in self.rows.items()}


def fetch_season_results(client: JolpicaClient, year: int) -> SeasonResults:
    """Fetch (normally from cache) the season's race, sprint and qualifying results."""
    out = SeasonResults()
    for path, key, kind in RESULT_ENDPOINTS:
        races = client.collect(f"{year}/{path}", "RaceTable", "Races", key).items
        out.rows[kind] = {int(race["round"]): list(race.get(key, [])) for race in races}
    return out


@dataclass
class EventTiming:
    """Race laps and pit stops of one event, unvalidated."""

    laps: list[dict[str, Any]] = field(default_factory=list)
    pit_stops: list[dict[str, Any]] = field(default_factory=list)


def fetch_event(client: JolpicaClient, year: int, round_number: int) -> EventTiming:
    """Fetch an event's race laps and pit stops.

    Raises:
        HttpFetchError: On HTTP failure.
        JolpicaPagingError: If pages are inconsistent.
    """
    laps = client.collect(f"{year}/{round_number}/laps.json", "RaceTable", "Races", "Laps")
    pits = client.collect(f"{year}/{round_number}/pitstops.json", "RaceTable", "Races", "PitStops")
    return EventTiming(
        laps=[lap for race in laps.items for lap in race.get("Laps", [])],
        pit_stops=[stop for race in pits.items for stop in race.get("PitStops", [])],
    )


def _issue(rule: str, severity: Severity, detail: str, **key: Any) -> QualityIssue:
    entity = str(key.pop("entity", "session"))
    return QualityIssue(
        entity_type=entity, entity_key=key, rule=rule, severity=severity, detail=detail
    )


@dataclass
class _Builder:
    event: EventInfo
    drivers: dict[str, str]
    tables: dict[str, KeyedRows] = field(
        default_factory=lambda: {name: KeyedRows(getattr(schema, name)) for name in TABLES}
    )
    issues: list[QualityIssue] = field(default_factory=list)
    unresolved: Counter[tuple[str, str, str]] = field(default_factory=Counter)

    def driver(self, jolpica_id: str, session_id: str, table: str) -> str | None:
        driver_id = self.drivers.get(jolpica_id)
        if driver_id is None:
            self.unresolved[(session_id, jolpica_id, table)] += 1
        return driver_id

    def add[M: BaseModel](
        self,
        table: str,
        model: type[M],
        records: Sequence[dict[str, Any]],
        translate: Callable[[M], Any],
    ) -> None:
        valid, problems = validate_records(model, records, table, _KEYS)
        self.issues += problems
        for record in valid:
            self.put(table, record, translate)

    def put[M: BaseModel](self, table: str, record: M, translate: Callable[[M], Any]) -> None:
        """Translate one validated record and add its row; report a failure."""
        try:
            translated = translate(record)
        except ValueError as exc:
            self.issues.append(
                invalid_record_issue(table, record.model_dump(by_alias=True), exc, _KEYS)
            )
            return
        if translated is None:
            return
        value, issues = translated
        self.issues += issues
        self.tables[table].add(model_row(value))

    def finish(self) -> None:
        for (session_id, jolpica_id, table), count in sorted(self.unresolved.items()):
            self.issues.append(
                _issue(
                    "unresolved_driver",
                    Severity.ERROR,
                    f"{count} {table} records for Jolpica driver {jolpica_id!r} not stored: "
                    "driver not in the reference data",
                    entity=table,
                    session_id=session_id,
                    jolpica_driver=jolpica_id,
                )
            )
        for name, rows in self.tables.items():
            if rows.duplicates:
                self.issues.append(
                    _issue(
                        "duplicate_records",
                        Severity.INFO,
                        f"{rows.duplicates} identical {name} records dropped",
                        entity=name,
                        event_id=self.event.event_id,
                    )
                )
            if rows.conflicts:
                self.issues.append(
                    _issue(
                        "conflicting_duplicates",
                        Severity.ERROR,
                        f"{rows.conflicts} {name} records share a key with different "
                        "values; the first was kept",
                        entity=name,
                        event_id=self.event.event_id,
                    )
                )


def build_event_rows(
    event: EventInfo,
    results: dict[SessionType, list[dict[str, Any]]],
    timing: EventTiming,
    drivers: dict[str, str],
    timezones: CircuitTimezones,
) -> tuple[dict[str, KeyedRows], list[QualityIssue]]:
    """Translate an event's Jolpica records into rows, reporting every record not stored.

    Returns:
        ``(table name → rows, issues)``.
    """
    builder = _Builder(event, drivers)
    for _, _, kind in RESULT_ENDPOINTS:
        rows = results.get(kind, [])
        if not rows:
            continue
        session = event.sessions.get(kind)
        if session is None:
            builder.issues.append(
                _issue(
                    "session_not_listed",
                    Severity.ERROR,
                    f"{len(rows)} {kind.value} results for a session the schedule does not "
                    "list; not stored",
                    event_id=event.event_id,
                )
            )
            continue
        session_id = session[0]
        if kind is SessionType.Q:

            def quali(row: JQualifyingResult, sid: str = session_id) -> Any:
                driver_id = builder.driver(row.driver.driver_id, sid, "session_result")
                return (
                    None if driver_id is None else (to_qualifying_result(sid, driver_id, row), [])
                )

            builder.add("session_result", JQualifyingResult, rows, quali)
        else:

            def race(row: JResult, sid: str = session_id) -> Any:
                driver_id = builder.driver(row.driver.driver_id, sid, "session_result")
                if driver_id is None:
                    return None
                translated = to_race_result(sid, driver_id, row)
                return translated.value, translated.issues

            builder.add("session_result", JResult, rows, race)

    race_session = event.sessions.get(SessionType.R)
    if (timing.laps or timing.pit_stops) and race_session is None:
        builder.issues.append(
            _issue(
                "session_not_listed",
                Severity.ERROR,
                "laps or pit stops exist but the schedule lists no race; not stored",
                event_id=event.event_id,
            )
        )
    elif race_session is not None:
        race_id = race_session[0]
        laps, problems = validate_records(JLap, timing.laps, "lap", ("number",))
        builder.issues += problems
        for lap in laps:

            def one_lap(record: JLapTiming, number: int = lap.number) -> Any:
                driver_id = builder.driver(record.driver_id, race_id, "lap")
                if driver_id is None:
                    return None
                return to_lap(race_id, driver_id, number, record), []

            for timing_record in lap.timings:
                builder.put("lap", timing_record, one_lap)
        _drop_laps_after_retirement(builder, race_id)
        _add_pit_stops(builder, event, race_id, timing.pit_stops, timezones)
    builder.finish()
    return builder.tables, builder.issues


def _drop_laps_after_retirement(builder: _Builder, race_id: str) -> None:
    """Remove lap timings numbered beyond the driver's classified lap count.

    Jolpica occasionally carries a stray timing (no position) on a lap the driver
    never reached, e.g. a lap-46 time for a driver who retired on lap 23. Such a
    record contradicts Jolpica's own result, so it is reported and not stored.
    """
    classified_laps = {
        row["driver_id"]: row["number_of_laps"]
        for row in builder.tables["session_result"].rows.values()
        if row["session_id"] == race_id and row["number_of_laps"] is not None
    }
    laps = builder.tables["lap"].rows
    beyond = [
        key
        for key, row in laps.items()
        if row["session_id"] == race_id
        and row["lap_number"] > classified_laps.get(row["driver_id"], row["lap_number"])
    ]
    if not beyond:
        return
    examples = ", ".join(
        f"{laps[key]['driver_id']} lap {laps[key]['lap_number']} "
        f"(result: {classified_laps[laps[key]['driver_id']]} laps)"
        for key in beyond[:5]
    )
    for key in beyond:
        del laps[key]
    builder.issues.append(
        _issue(
            "lap_after_retirement",
            Severity.WARNING,
            f"{len(beyond)} lap timings beyond the driver's classified laps not stored: "
            f"{examples}",
            session_id=race_id,
        )
    )


def _add_pit_stops(
    builder: _Builder,
    event: EventInfo,
    race_id: str,
    records: list[dict[str, Any]],
    timezones: CircuitTimezones,
) -> None:
    if not records:
        return
    zone = timezones.zone(event.circuit_id)
    race_start = event.race_start_utc
    if zone is None or race_start is None:
        missing = "circuit time zone" if zone is None else "race start time"
        builder.issues.append(
            _issue(
                "pit_time_unconvertible",
                Severity.ERROR,
                f"{len(records)} pit stops not stored: no {missing} to convert local times",
                session_id=race_id,
                circuit_id=event.circuit_id,
            )
        )
        return

    def stop(record: JPitStop) -> Any:
        driver_id = builder.driver(record.driver_id, race_id, "pit_stop")
        if driver_id is None:
            return None
        translated = to_pit_stop(race_id, driver_id, record, race_start, zone)
        return translated.value, translated.issues

    builder.add("pit_stop", JPitStop, records, stop)
    early = [
        row["time_utc"]
        for row in builder.tables["pit_stop"].rows.values()
        if row["session_id"] == race_id and row["time_utc"] < race_start
    ]
    if early:
        minutes = (race_start - min(early)).total_seconds() / 60
        builder.issues.append(
            _issue(
                "pit_before_race_start",
                Severity.WARNING,
                f"{len(early)} pit stops are timed before the recorded race start "
                f"{race_start.isoformat()} (earliest by {minutes:.0f} min); the recorded "
                "start time is probably wrong",
                session_id=race_id,
            )
        )


def _foreign_sessions(engine_connection: Any, table: Any, session_ids: list[str]) -> set[str]:
    query = (
        select(table.c.session_id)
        .where(table.c.session_id.in_(session_ids), table.c.source_provider != PROVIDER.value)
        .distinct()
    )
    return {str(row[0]) for row in engine_connection.execute(query)}


def _write_event(
    engine: Engine,
    event: EventInfo,
    tables: dict[str, KeyedRows],
    fetched: dict[str, set[str]],
    recorder: RunRecorder,
) -> list[QualityIssue]:
    """Write an event's rows in one transaction.

    Args:
        engine: Database engine.
        event: The event.
        tables: Rows by table name.
        fetched: Table name → sessions whose data was fetched (for stale checks).
        recorder: Run being recorded.

    Returns:
        Issues found while writing.
    """
    issues: list[QualityIssue] = []
    with engine.begin() as connection:
        for name in TABLES:
            rows = tables[name]
            session_ids = sorted(fetched[name])
            foreign = (
                _foreign_sessions(connection, rows.table, session_ids) if session_ids else set()
            )
            for session_id in sorted(foreign):
                issues.append(
                    _issue(
                        "session_has_other_source",
                        Severity.ERROR,
                        f"{name} rows from another provider exist; Jolpica rows not stored",
                        entity=name,
                        session_id=session_id,
                    )
                )
            values = [row for row in rows.rows.values() if row["session_id"] not in foreign]
            result = upsert_rows(
                connection, rows.table, values, run_id=recorder.run_id, provider=PROVIDER
            )
            recorder.stats[f"{name}_inserted"] += result.inserted
            recorder.stats[f"{name}_updated"] += result.updated
            recorder.stats[f"{name}_unchanged"] += result.unchanged
            issues += change_issues(result)
            for session_id in session_ids:
                if session_id in foreign:
                    continue
                keys = {key for key, row in rows.rows.items() if row["session_id"] == session_id}
                stale = count_stale_rows(connection, rows.table, session_id, keys)
                if stale:
                    issues.append(
                        _issue(
                            "row_missing_upstream",
                            Severity.WARNING,
                            f"{stale} stored {name} rows are no longer returned by Jolpica; kept",
                            entity=name,
                            session_id=session_id,
                        )
                    )
    return issues


def ingest_jolpica_timing(
    *,
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    config: JolpicaTimingConfig,
    clock: Clock,
    timezones: CircuitTimezones,
) -> IngestSummary:
    """Run the Jolpica timing ingestion.

    A failure fetching one event is recorded as an error and the run continues;
    the run then ends ``partial``.

    Args:
        engine: Database engine (schema current, reference data loaded).
        http: Rate-limited HTTP client for Jolpica.
        raw_root: Root directory of the raw store.
        config: Seasons, events and cache options.
        clock: Clock.
        timezones: Curated circuit time zones.

    Returns:
        Run summary.
    """
    params: dict[str, Any] = {"seasons": list(config.seasons), "refresh": config.refresh}
    if config.events:
        params["events"] = list(config.events)
    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        client = JolpicaClient(make_fetcher(engine, http, raw_root, recorder, clock, config))
        drivers = load_driver_map(engine)
        if not drivers:
            recorder.record_issues(
                [
                    _issue(
                        "reference_data_missing",
                        Severity.ERROR,
                        "no Jolpica drivers registered; run `apex ingest jolpica` first",
                        entity="season",
                    )
                ]
            )
        for year in config.seasons if drivers else ():
            if year >= OPENF1_FIRST_YEAR:
                recorder.record_issues(
                    [
                        _issue(
                            "season_has_openf1_timing",
                            Severity.ERROR,
                            f"timing from {OPENF1_FIRST_YEAR} is loaded from OpenF1; use "
                            "`apex report reconciliation` to compare Jolpica",
                            entity="season",
                            season=year,
                        )
                    ]
                )
                continue
            _ingest_season(engine, client, year, drivers, config, timezones, recorder)
    assert recorder.status is not None
    return IngestSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value,
        stats=dict(recorder.stats),
        issues=dict(recorder.issue_counts),
    )


def make_fetcher(
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    recorder: RunRecorder,
    clock: Clock,
    config: JolpicaTimingConfig,
) -> CachingFetcher:
    """Caching fetcher for Jolpica: earlier seasons are final, the current one ages."""
    current_year = clock.now().year

    def is_fresh(path: str, params: dict[str, str], fetched_at: datetime) -> bool:
        match = _SEASON_PATH.match(path)
        if match and int(match.group(1)) < current_year:
            return True
        return fetched_at + config.current_season_max_age > clock.now()

    return CachingFetcher(
        http=http,
        store=RawStore(engine, raw_root),
        recorder=recorder,
        clock=clock,
        provider=PROVIDER,
        licence_note=LICENCE_NOTE,
        is_fresh=is_fresh,
        refresh=config.refresh,
    )


def _ingest_season(
    engine: Engine,
    client: JolpicaClient,
    year: int,
    drivers: dict[str, str],
    config: JolpicaTimingConfig,
    timezones: CircuitTimezones,
    recorder: RunRecorder,
) -> None:
    logger.info("loading Jolpica timing for %d", year)
    try:
        results = fetch_season_results(client, year)
    except (HttpFetchError, JolpicaPagingError) as exc:
        recorder.record_issues(
            [
                _issue(
                    "fetch_failed",
                    Severity.ERROR,
                    f"season results not loaded: {exc}",
                    entity="season",
                    season=year,
                )
            ]
        )
        return
    for event in load_events(engine, year):
        if config.events and event.event_id not in config.events:
            continue
        event_results = results.for_event(event.round)
        race = event.sessions.get(SessionType.R)
        timing = EventTiming()
        if (
            race is not None
            and race[1] != SessionLifecycle.CANCELLED.value
            and (event_results.get(SessionType.R))
        ):
            try:
                timing = fetch_event(client, year, event.round)
            except (HttpFetchError, JolpicaPagingError) as exc:
                recorder.record_issues(
                    [
                        _issue(
                            "fetch_failed",
                            Severity.ERROR,
                            f"laps and pit stops not loaded: {exc}",
                            event_id=event.event_id,
                        )
                    ]
                )
                continue
        tables, issues = build_event_rows(event, event_results, timing, drivers, timezones)
        fetched = {
            "session_result": {event.sessions[k][0] for k in event_results if k in event.sessions},
            "lap": {race[0]} if race is not None and event_results.get(SessionType.R) else set(),
            "pit_stop": (
                {race[0]} if race is not None and event_results.get(SessionType.R) else set()
            ),
        }
        recorder.record_issues(issues)
        recorder.record_issues(_write_event(engine, event, tables, fetched, recorder))
        recorder.stats["events_loaded"] += 1


__all__ = [
    "OPENF1_FIRST_YEAR",
    "PIPELINE",
    "EventInfo",
    "EventTiming",
    "JolpicaTimingConfig",
    "SeasonResults",
    "build_event_rows",
    "fetch_event",
    "fetch_season_results",
    "ingest_jolpica_timing",
    "load_driver_map",
    "load_events",
    "make_event_id",
]
