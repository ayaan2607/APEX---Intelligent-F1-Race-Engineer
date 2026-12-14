"""Reference-data ingestion from the Jolpica F1 API.

For each requested season this loads circuits, events, sessions, drivers, teams,
team seasons and session entries (race, qualifying and sprint) into ``ref``, maps
Jolpica identifiers in ``ref.source_id_map``, and records every raw response,
every value change and every data problem. Re-running with an unchanged cache makes
no HTTP requests and no row changes.

Only columns Jolpica provides are written, so values curated from other sources
(layouts, timezones, power units, session end times) are never overwritten, and a
session already ``completed`` or ``cancelled`` is never downgraded.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Engine, Table, select

from apex.core.clock import Clock
from apex.domain.enums import (
    EXPECTED_SESSIONS,
    EventFormat,
    Provider,
    SessionLifecycle,
    SessionType,
)
from apex.domain.identifiers import make_event_id, make_session_id
from apex.domain.lineage import LineageMap
from apex.domain.quality import QualityIssue, Severity
from apex.domain.reference import Season, SessionEntry, Team, TeamSeason
from apex.domain.rules import SeasonRules, era_for_year
from apex.ingestion.runs import RunRecorder
from apex.sources.http import HttpFetchError, PoliteHttpClient, RawResponse
from apex.sources.jolpica.client import JolpicaClient, JolpicaPagingError
from apex.sources.jolpica.schemas import JConstructor, JDriver, JEntry, JRace
from apex.sources.jolpica.translate import (
    listed_sessions,
    to_circuit,
    to_driver,
    to_event,
    to_sessions,
    to_slug,
)
from apex.storage import schema
from apex.storage.raw_store import RawStore, RawStoreIntegrityError
from apex.storage.repositories.reference import UpsertResult, register_ids, upsert_rows

logger = logging.getLogger(__name__)

PIPELINE = "jolpica_reference"
PROVIDER = Provider.JOLPICA
LICENCE_NOTE = (
    "Jolpica F1 API; the provider states no licence (checked 2026-12-14). "
    "Personal, non-commercial research use; not redistributed."
)
RESULT_ENDPOINTS = (
    ("results.json", "Results", "R"),
    ("qualifying.json", "QualifyingResults", "Q"),
    ("sprint.json", "SprintResults", "S"),
)
_SEASON_PATH = re.compile(r"^(\d{4})/")
_STICKY_LIFECYCLES = {SessionLifecycle.COMPLETED.value, SessionLifecycle.CANCELLED.value}


@dataclass(frozen=True)
class JolpicaIngestConfig:
    """What to ingest.

    Attributes:
        seasons: Seasons to load in full.
        refresh: Ignore the cache and re-fetch every page.
        current_season_max_age: Cache lifetime for the current (or a future) season.
            Responses for earlier seasons are cached permanently.
    """

    seasons: tuple[int, ...]
    refresh: bool = False
    current_season_max_age: timedelta = timedelta(hours=24)


@dataclass
class IngestSummary:
    """Outcome of a run."""

    run_id: str
    status: str
    stats: dict[str, int] = field(default_factory=dict)
    issues: dict[str, int] = field(default_factory=dict)


class CachingFetcher:
    """Serves pages from the raw store when fresh, otherwise from the network.

    Every network response is saved unchanged before it is parsed.
    """

    def __init__(
        self,
        *,
        http: PoliteHttpClient,
        store: RawStore,
        recorder: RunRecorder,
        clock: Clock,
        refresh: bool,
        max_age: Callable[[str], timedelta | None],
    ) -> None:
        """Create the fetcher."""
        self._http = http
        self._store = store
        self._recorder = recorder
        self._clock = clock
        self.refresh = refresh
        self._max_age = max_age

    def __call__(self, path: str, params: dict[str, str]) -> RawResponse:
        """Return the page for ``path`` and ``params``."""
        if not self.refresh:
            cached = None
            try:
                cached = self._store.latest(PROVIDER, path, params)
            except RawStoreIntegrityError as exc:
                self._recorder.record_issues(
                    [
                        QualityIssue(
                            entity_type="raw_artifact",
                            entity_key={"endpoint": path, "params": params},
                            rule="cache_integrity",
                            severity=Severity.WARNING,
                            detail=f"{exc}; re-fetching",
                        )
                    ]
                )
            max_age = self._max_age(path)
            if cached is not None and (
                max_age is None or cached.fetched_at + max_age > self._clock.now()
            ):
                self._recorder.stats["cache_hits"] += 1
                return RawResponse(
                    url=path,
                    status=cached.http_status or 200,
                    content=cached.content,
                    fetched_at=cached.fetched_at,
                    params=params,
                )
        response = self._http.get(path, params)
        self._store.save(
            run_id=self._recorder.run_id,
            provider=PROVIDER,
            endpoint=path,
            params=params,
            content=response.content,
            fetched_at=response.fetched_at,
            http_status=response.status,
            licence_note=LICENCE_NOTE,
        )
        self._recorder.stats["http_requests"] += 1
        return response


def _row(model: BaseModel, *, exclude: Iterable[str] = ()) -> dict[str, Any]:
    """Model fields as a DB row, enums as their values."""
    data = model.model_dump(exclude=set(exclude))
    return {k: v.value if isinstance(v, Enum) else v for k, v in data.items()}


def _invalid(entity_type: str, record: dict[str, Any], exc: ValidationError) -> QualityIssue:
    snippet = json.dumps(record, default=str)[:500]
    errors = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
    return QualityIssue(
        entity_type=entity_type,
        entity_key={k: record.get(k) for k in ("season", "round", "driverId", "constructorId")},
        rule="invalid_record",
        severity=Severity.ERROR,
        detail=f"record not stored ({errors}); source: {snippet}",
    )


def _validate[M: BaseModel](
    model: type[M], records: Iterable[dict[str, Any]], entity_type: str
) -> tuple[list[M], list[QualityIssue]]:
    valid: list[M] = []
    issues: list[QualityIssue] = []
    for record in records:
        try:
            valid.append(model.model_validate(record))
        except ValidationError as exc:
            issues.append(_invalid(entity_type, record, exc))
    return valid, issues


def _change_issues(result: UpsertResult) -> list[QualityIssue]:
    return [
        QualityIssue(
            entity_type=change.table,
            entity_key={k: str(v) for k, v in change.key.items()},
            rule="value_changed",
            severity=Severity.INFO,
            detail=f"{change.column}: {change.old!r} -> {change.new!r} (raw files keep both)",
        )
        for change in result.changes
    ]


class _SeasonLoader:
    """Loads one season; collects rows and issues, then writes in one transaction."""

    def __init__(
        self,
        year: int,
        client: JolpicaClient,
        lineage: LineageMap,
        rules: SeasonRules | None,
        clock: Clock,
    ) -> None:
        self.year = year
        self.client = client
        self.lineage = lineage
        self.rules = rules
        self.clock = clock
        self.issues: list[QualityIssue] = []
        self.driver_ids: dict[str, str] = {}
        self.team_ids: dict[str, str] = {}
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.ids: list[tuple[str, str, str]] = []

    def issue(self, rule: str, severity: Severity, detail: str, **key: Any) -> None:
        self.issues.append(
            QualityIssue(
                entity_type="event" if "round" in key else "season",
                entity_key={"season": self.year, **key},
                rule=rule,
                severity=severity,
                detail=detail,
            )
        )

    def load(self) -> None:
        def collect(name: str, table: str, key: str, result_key: str | None = None) -> Any:
            return self.client.collect(f"{self.year}/{name}", table, key, result_key).items

        race_items = collect("races.json", "RaceTable", "Races")
        driver_items = collect("drivers.json", "DriverTable", "Drivers")
        constructor_items = collect("constructors.json", "ConstructorTable", "Constructors")
        result_items = {
            code: collect(path, "RaceTable", "Races", key) for path, key, code in RESULT_ENDPOINTS
        }

        races, issues = _validate(JRace, race_items, "event")
        self.issues += issues
        drivers, issues = _validate(JDriver, driver_items, "driver")
        self.issues += issues
        constructors, issues = _validate(JConstructor, constructor_items, "team")
        self.issues += issues

        entries = self._entries(result_items)
        for entry in entries.embedded_drivers:
            if entry.driver_id not in {d.driver_id for d in drivers}:
                drivers.append(entry)
        for team in entries.embedded_constructors:
            if team.constructor_id not in {c.constructor_id for c in constructors}:
                constructors.append(team)

        self._drivers(drivers)
        self._teams(constructors)
        self._races(races, entries.completed)
        self.rows["session_entry"] = self._entry_rows(entries.rows)

    @dataclass
    class _Entries:
        rows: list[tuple[str, JEntry]] = field(default_factory=list)
        completed: dict[str, set[str]] = field(default_factory=dict)
        embedded_drivers: list[JDriver] = field(default_factory=list)
        embedded_constructors: list[JConstructor] = field(default_factory=list)

    def _entries(self, result_items: dict[str, list[dict[str, Any]]]) -> _SeasonLoader._Entries:
        out = _SeasonLoader._Entries()
        for code, races in result_items.items():
            key = {"R": "Results", "Q": "QualifyingResults", "S": "SprintResults"}[code]
            for race in races:
                event_id = make_event_id(int(race["season"]), int(race["round"]))
                rows, issues = _validate(JEntry, race.get(key, []), "session_entry")
                self.issues += issues
                if rows:
                    out.completed.setdefault(event_id, set()).add(code)
                for row in rows:
                    out.rows.append((f"{event_id}-{code}", row))
                    out.embedded_drivers.append(row.driver)
                    out.embedded_constructors.append(row.constructor)
        return out

    def _drivers(self, drivers: list[JDriver]) -> None:
        rows: dict[str, dict[str, Any]] = {}
        for jdriver in drivers:
            translated = to_driver(jdriver)
            self.issues += translated.issues
            driver = translated.value
            self.driver_ids[jdriver.driver_id] = driver.driver_id
            rows[driver.driver_id] = _row(driver)
            self.ids.append(("driver", jdriver.driver_id, driver.driver_id))
        self.rows["driver"] = list(rows.values())

    def _teams(self, constructors: list[JConstructor]) -> None:
        teams: dict[str, dict[str, Any]] = {}
        seasons: dict[str, dict[str, Any]] = {}
        for constructor in constructors:
            slug = to_slug(constructor.constructor_id, "team")
            self.issues += slug.issues
            team_id = slug.value
            lineage = self.lineage.lineage_of(team_id)
            if lineage is None:
                lineage = team_id
                self.issues.append(
                    QualityIssue(
                        entity_type="team",
                        entity_key={"team_id": team_id},
                        rule="lineage_not_curated",
                        severity=Severity.INFO,
                        detail="team is not in team_lineage.toml; it is its own lineage",
                    )
                )
            team = Team(team_id=team_id, name=constructor.name, lineage_id=lineage)
            season = TeamSeason(team_id=team_id, year=self.year, display_name=constructor.name)
            self.team_ids[constructor.constructor_id] = team_id
            teams[team_id] = _row(team)
            seasons[team_id] = _row(season, exclude={"power_unit"})
            self.ids.append(("team", constructor.constructor_id, team_id))
        self.rows["team"] = list(teams.values())
        self.rows["team_season"] = list(seasons.values())

    def _races(self, races: list[JRace], completed: dict[str, set[str]]) -> None:
        circuits: dict[str, dict[str, Any]] = {}
        events: list[dict[str, Any]] = []
        sessions: list[dict[str, Any]] = []
        now = self.clock.now()
        rounds = sorted(race.round for race in races)
        if rounds != list(range(1, len(rounds) + 1)):
            self.issue("rounds_not_contiguous", Severity.WARNING, f"rounds are {rounds}")
        for race in races:
            if race.season != self.year:
                self.issue(
                    "season_mismatch",
                    Severity.ERROR,
                    f"race lists season {race.season}; not stored",
                    round=race.round,
                )
                continue
            circuit = to_circuit(race.circuit)
            self.issues += circuit.issues
            circuits[circuit.value.circuit_id] = _row(circuit.value, exclude={"timezone"})
            self.ids.append(("circuit", race.circuit.circuit_id, circuit.value.circuit_id))
            try:
                event = to_event(race, circuit.value.circuit_id).value
            except ValueError as exc:
                self.issue(
                    "invalid_race_time", Severity.ERROR, f"{exc}; not stored", round=race.round
                )
                continue
            self._check_format(race, event.format)
            events.append(_row(event, exclude={"layout_id"}))
            self.ids.append(("event", f"{race.season}/{race.round}", event.event_id))
            done = {SessionType(code) for code in completed.get(event.event_id, set())}
            translated = to_sessions(race, done, now)
            self.issues += translated.issues
            sessions += [_row(s, exclude={"end_utc"}) for s in translated.value]
        self.rows["circuit"] = list(circuits.values())
        self.rows["event"] = events
        self.rows["session"] = sessions

    def _check_format(self, race: JRace, event_format: EventFormat) -> None:
        listed = set(listed_sessions(race))
        expected = set(EXPECTED_SESSIONS[event_format])
        for missing in sorted(expected - listed):
            self.issue(
                "expected_session_missing",
                Severity.WARNING,
                f"{event_format.value} weekend has no {missing.value} listed; no row created",
                round=race.round,
            )
        for extra in sorted(listed - expected):
            self.issue(
                "unexpected_session",
                Severity.WARNING,
                f"{extra.value} listed but not part of a {event_format.value} weekend",
                round=race.round,
            )
        if self.rules is None:
            self.issue("no_season_rules", Severity.WARNING, "no regulations file for this season")
            return
        if (
            event_format is not EventFormat.CONVENTIONAL
            and event_format != self.rules.sprint.format
        ):
            self.issue(
                "format_differs_from_rules",
                Severity.WARNING,
                f"inferred {event_format.value}, season rules say "
                f"{self.rules.sprint.format.value if self.rules.sprint.format else 'no sprints'}",
                round=race.round,
            )

    def _entry_rows(self, entries: list[tuple[str, JEntry]]) -> list[dict[str, Any]]:
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        numbers: dict[tuple[str, int], str] = {}
        known_sessions = {row["session_id"] for row in self.rows.get("session", [])}
        for session_id, entry in entries:
            driver_id = self.driver_ids.get(entry.driver.driver_id)
            team_id = self.team_ids.get(entry.constructor.constructor_id)
            key = {"session_id": session_id, "jolpica_driver": entry.driver.driver_id}
            if session_id not in known_sessions:
                self.issues.append(
                    QualityIssue(
                        entity_type="session_entry",
                        entity_key=key,
                        rule="session_not_listed",
                        severity=Severity.ERROR,
                        detail="results exist for a session the schedule does not list; "
                        "not stored",
                    )
                )
                continue
            if driver_id is None or team_id is None:
                self.issues.append(
                    QualityIssue(
                        entity_type="session_entry",
                        entity_key=key,
                        rule="unresolved_identity",
                        severity=Severity.ERROR,
                        detail="driver or constructor could not be resolved; not stored",
                    )
                )
                continue
            if (session_id, driver_id) in rows:
                self.issues.append(
                    QualityIssue(
                        entity_type="session_entry",
                        entity_key=key,
                        rule="duplicate_entry",
                        severity=Severity.ERROR,
                        detail="driver listed twice in one session; second row not stored",
                    )
                )
                continue
            holder = numbers.get((session_id, entry.number))
            if holder is not None:
                self.issues.append(
                    QualityIssue(
                        entity_type="session_entry",
                        entity_key=key,
                        rule="duplicate_car_number",
                        severity=Severity.ERROR,
                        detail=f"car {entry.number} already used by {holder}; not stored",
                    )
                )
                continue
            try:
                model = SessionEntry(
                    session_id=session_id,
                    driver_id=driver_id,
                    team_id=team_id,
                    car_number=entry.number,
                )
            except ValidationError as exc:
                self.issues.append(_invalid("session_entry", key, exc))
                continue
            numbers[(session_id, entry.number)] = driver_id
            rows[(session_id, driver_id)] = _row(model)
        return list(rows.values())


def _preserve_lifecycles(connection: Connection, rows: list[dict[str, Any]]) -> None:
    """Keep completed/cancelled lifecycles set earlier (e.g. confirmed by FastF1)."""
    if not rows:
        return
    ids = [row["session_id"] for row in rows]
    query = select(schema.session.c.session_id, schema.session.c.lifecycle).where(
        schema.session.c.session_id.in_(ids)
    )
    sticky = {sid: lc for sid, lc in connection.execute(query) if lc in _STICKY_LIFECYCLES}
    for row in rows:
        if row["session_id"] in sticky:
            row["lifecycle"] = sticky[row["session_id"]]


_WRITE_ORDER: tuple[tuple[str, Table], ...] = (
    ("circuit", schema.circuit),
    ("event", schema.event),
    ("driver", schema.driver),
    ("team", schema.team),
    ("team_season", schema.team_season),
    ("session", schema.session),
    ("session_entry", schema.session_entry),
)


def _write_season(
    engine: Engine, loader: _SeasonLoader, recorder: RunRecorder
) -> list[QualityIssue]:
    issues: list[QualityIssue] = []
    with engine.begin() as connection:
        _preserve_lifecycles(connection, loader.rows.get("session", []))
        for name, table in _WRITE_ORDER:
            result = upsert_rows(
                connection,
                table,
                loader.rows.get(name, []),
                run_id=recorder.run_id,
                provider=PROVIDER,
            )
            recorder.stats[f"{name}_inserted"] += result.inserted
            recorder.stats[f"{name}_updated"] += result.updated
            recorder.stats[f"{name}_unchanged"] += result.unchanged
            issues += _change_issues(result)
        inserted, conflicts = register_ids(
            connection, PROVIDER, loader.ids, run_id=recorder.run_id
        )
        recorder.stats["source_ids_inserted"] += inserted
    for conflict in conflicts:
        issues.append(
            QualityIssue(
                entity_type=conflict.entity_type,
                entity_key={"jolpica_id": conflict.external_id},
                rule="id_mapping_conflict",
                severity=Severity.ERROR,
                detail=(
                    f"already mapped to {conflict.existing_apex_id!r}; new mapping "
                    f"{conflict.new_apex_id!r} not stored"
                ),
            )
        )
    return issues


def _load_seasons_table(
    engine: Engine, client: JolpicaClient, recorder: RunRecorder
) -> list[QualityIssue]:
    items = client.collect("seasons.json", "SeasonTable", "Seasons").items
    rows: list[dict[str, Any]] = []
    issues: list[QualityIssue] = []
    for item in items:
        try:
            year = int(item["season"])
            season = Season(year=year, regulation_era=era_for_year(year))
        except (KeyError, ValueError) as exc:
            issues.append(
                QualityIssue(
                    entity_type="season",
                    entity_key={"season": item.get("season")},
                    rule="invalid_record",
                    severity=Severity.ERROR,
                    detail=f"season not stored: {exc}",
                )
            )
            continue
        rows.append(_row(season))
    with engine.begin() as connection:
        result = upsert_rows(
            connection, schema.season, rows, run_id=recorder.run_id, provider=PROVIDER
        )
    recorder.stats["season_inserted"] += result.inserted
    recorder.stats["season_updated"] += result.updated
    recorder.stats["season_unchanged"] += result.unchanged
    return issues + _change_issues(result)


def ingest_jolpica_reference(
    *,
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    config: JolpicaIngestConfig,
    clock: Clock,
    lineage: LineageMap,
    rules: dict[int, SeasonRules],
) -> IngestSummary:
    """Run the reference ingestion.

    A failure fetching one season (HTTP or paging) is recorded as an error issue and
    the run continues with the next season; the run then ends ``partial``.

    Args:
        engine: Database engine (schema must be current).
        http: Rate-limited HTTP client for Jolpica.
        raw_root: Root directory of the raw store.
        config: Seasons and cache options.
        clock: Clock.
        lineage: Curated team lineages.
        rules: Season rules by year.

    Returns:
        Run summary.
    """
    params = {"seasons": list(config.seasons), "refresh": config.refresh}
    current_year = clock.now().year

    def max_age(path: str) -> timedelta | None:
        match = _SEASON_PATH.match(path)
        if match and int(match.group(1)) < current_year:
            return None
        return config.current_season_max_age

    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        fetch = CachingFetcher(
            http=http,
            store=RawStore(engine, raw_root),
            recorder=recorder,
            clock=clock,
            refresh=config.refresh,
            max_age=max_age,
        )
        client = JolpicaClient(fetch)
        recorder.record_issues(_load_seasons_table(engine, client, recorder))
        reported_lineage: set[str] = set()
        for year in config.seasons:
            logger.info("ingesting season %d", year)
            loader = _SeasonLoader(year, client, lineage, rules.get(year), clock)
            try:
                try:
                    loader.load()
                except JolpicaPagingError:
                    if config.refresh:
                        raise
                    # Cached pages of the current season can disagree once upstream
                    # changes; fetch the season again from the network.
                    logger.warning("season %d pages inconsistent; refreshing", year)
                    fetch.refresh = True
                    loader = _SeasonLoader(year, client, lineage, rules.get(year), clock)
                    try:
                        loader.load()
                    finally:
                        fetch.refresh = False
            except (HttpFetchError, JolpicaPagingError) as exc:
                recorder.record_issues(
                    [
                        QualityIssue(
                            entity_type="season",
                            entity_key={"season": year},
                            rule="fetch_failed",
                            severity=Severity.ERROR,
                            detail=f"season not loaded: {exc}",
                        )
                    ]
                )
                continue
            issues = []
            for issue in loader.issues:
                if issue.rule == "lineage_not_curated":
                    team = str(issue.entity_key["team_id"])
                    if team in reported_lineage:
                        continue
                    reported_lineage.add(team)
                issues.append(issue)
            recorder.record_issues(issues)
            recorder.record_issues(_write_season(engine, loader, recorder))
            recorder.stats["seasons_loaded"] += 1
    assert recorder.status is not None
    return IngestSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value,
        stats=dict(recorder.stats),
        issues=dict(recorder.issue_counts),
    )


__all__ = [
    "PIPELINE",
    "CachingFetcher",
    "IngestSummary",
    "JolpicaIngestConfig",
    "ingest_jolpica_reference",
    "make_session_id",
]
