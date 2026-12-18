"""Session timing ingestion from the OpenF1 historical API (2023 onwards).

For each requested season the OpenF1 session list is matched to APEX sessions
(loaded from Jolpica in Milestone 2). For every finished, matched session the
pipeline fetches drivers, results, laps, stints, pit stops, weather, race-control
messages and, for qualifying sessions, the starting grid; resolves OpenF1 car
numbers to APEX drivers; and writes everything for that session in one
transaction. Every raw response is saved; every record that cannot be stored is
reported. Re-running with an unchanged cache makes no requests and no changes.

Sessions that are live or ended less than 30 minutes ago are skipped: OpenF1 only
treats data outside that window as historical.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Engine, func, select, update

from apex.core.clock import Clock
from apex.core.ids import slugify
from apex.domain.enums import Provider, SessionLifecycle, SessionType
from apex.domain.pit_laps import pit_lap
from apex.domain.quality import QualityIssue, Severity
from apex.domain.reference import Driver, SessionEntry
from apex.domain.safety_car_messages import is_unknown
from apex.ingestion.common import (
    CachingFetcher,
    KeyedRows,
    change_issues,
    count_stale_rows,
    invalid_record_issue,
    model_row,
    validate_records,
)
from apex.ingestion.runs import RunRecorder
from apex.sources.http import HttpFetchError, PoliteHttpClient
from apex.sources.openf1.client import LIVE_MARGIN, OpenF1Client, OpenF1Error
from apex.sources.openf1.schemas import (
    ODriver,
    OLap,
    OPit,
    ORaceControl,
    OSession,
    OSessionResult,
    OStartingGrid,
    OStint,
    OWeather,
)
from apex.sources.openf1.translate import (
    session_type_for,
    to_grid,
    to_lap,
    to_pit,
    to_race_control,
    to_result,
    to_stint,
    to_weather,
)
from apex.storage import schema
from apex.storage.raw_store import RawStore
from apex.storage.repositories.reference import register_ids, upsert_rows

logger = logging.getLogger(__name__)

PIPELINE = "openf1_timing"
PROVIDER = Provider.OPENF1
LICENCE_NOTE = (
    "OpenF1 historical API, CC BY-NC-SA 4.0 (unofficial; checked 2026-12-14). "
    "Personal, non-commercial research use; not redistributed."
)
MATCH_TOLERANCE = timedelta(hours=2)
"""How far OpenF1's start time may be from the APEX schedule for a match."""
START_DIFF_TOLERANCE = timedelta(minutes=1)
SESSION_LIST_MAX_AGE = timedelta(hours=24)
SETTLE_TIME = timedelta(hours=24)
"""Responses fetched at least this long after a session ended are final."""
GRID_SESSIONS = {SessionType.Q, SessionType.SQ}
_KEYS = ("session_key", "driver_number", "lap_number", "stint_number", "date")


@dataclass(frozen=True)
class OpenF1IngestConfig:
    """What to ingest.

    Attributes:
        seasons: Seasons to load (OpenF1 covers 2023 onwards).
        refresh: Ignore the cache and re-fetch.
        event_ids: If given, only sessions of these events (e.g. ``2024-01``).
    """

    seasons: tuple[int, ...]
    refresh: bool = False
    event_ids: frozenset[str] | None = None


@dataclass
class IngestSummary:
    """Outcome of a run."""

    run_id: str
    status: str
    stats: dict[str, int] = field(default_factory=dict)
    issues: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ApexSession:
    """The APEX schedule entry an OpenF1 session is matched against."""

    session_id: str
    event_id: str
    session_type: SessionType
    lifecycle: str
    scheduled_date: Any
    start_utc: datetime | None


def _issue(
    rule: str, severity: Severity, detail: str, entity: str = "session", **key: Any
) -> QualityIssue:
    return QualityIssue(
        entity_type=entity, entity_key=key, rule=rule, severity=severity, detail=detail
    )


EVENT_MATCH_TOLERANCE = timedelta(hours=36)
"""How far an OpenF1 race may be from the APEX race for their events to match."""


def _near(apex_session: ApexSession, moment: datetime, tolerance: timedelta) -> bool:
    if apex_session.start_utc is not None:
        return abs(apex_session.start_utc - moment) <= tolerance
    return bool(apex_session.scheduled_date == moment.date())


def _match_event(
    meeting: Sequence[tuple[OSession, SessionType]], schedule: Sequence[ApexSession]
) -> str | None:
    """Return the APEX event of a meeting, found through its race date."""
    races = [o for o, kind in meeting if kind is SessionType.R]
    if len(races) != 1:
        return None
    events = {
        s.event_id
        for s in schedule
        if s.session_type is SessionType.R and _near(s, races[0].date_start, EVENT_MATCH_TOLERANCE)
    }
    return next(iter(events)) if len(events) == 1 else None


def match_sessions(
    sessions: Sequence[OSession], schedule: Sequence[ApexSession]
) -> tuple[dict[int, ApexSession], list[QualityIssue]]:
    """Match OpenF1 sessions to APEX sessions.

    Sessions are matched per meeting: the meeting's race identifies the APEX event
    (races within :data:`EVENT_MATCH_TOLERANCE`), then each session matches the
    event's session of the same type. This survives schedule changes (a session
    postponed by rain) and schedule errors in either source; the start-time
    difference is reported when the session is loaded. A meeting without a
    matching race falls back to matching each session by type and start time
    (within :data:`MATCH_TOLERANCE`). Testing and other non-championship sessions
    are reported at info level.

    Returns:
        ``(session_key -> APEX session, issues)``.
    """
    matches: dict[int, ApexSession] = {}
    issues: list[QualityIssue] = []
    used: dict[str, int] = {}
    meetings: dict[int, list[tuple[OSession, SessionType]]] = defaultdict(list)
    for osession in sessions:
        session_type = session_type_for(osession.session_name)
        if session_type is None:
            issues.append(
                _issue(
                    "not_championship_session",
                    Severity.INFO,
                    f"{osession.session_name!r} on {osession.date_start:%Y-%m-%d} is not a "
                    "championship session; not loaded",
                    openf1_session_key=osession.session_key,
                    name=osession.session_name,
                )
            )
            continue
        meetings[osession.meeting_key].append((osession, session_type))

    for meeting in meetings.values():
        event_id = _match_event(meeting, schedule)
        for osession, session_type in meeting:
            key: dict[str, Any] = {
                "openf1_session_key": osession.session_key,
                "name": osession.session_name,
            }
            if event_id is not None:
                candidates = [
                    s
                    for s in schedule
                    if s.event_id == event_id and s.session_type is session_type
                ]
                how = f"in event {event_id}"
            else:
                candidates = [
                    s
                    for s in schedule
                    if s.session_type is session_type
                    and _near(s, osession.date_start, MATCH_TOLERANCE)
                ]
                how = f"starting near {osession.date_start.isoformat()}"
            if len(candidates) != 1:
                issues.append(
                    _issue(
                        "unmatched_session",
                        Severity.ERROR,
                        f"{len(candidates)} APEX {session_type.value} sessions {how}; not loaded",
                        **key,
                    )
                )
                continue
            match = candidates[0]
            if match.session_id in used:
                issues.append(
                    _issue(
                        "duplicate_session_match",
                        Severity.ERROR,
                        f"{match.session_id} already matched OpenF1 session "
                        f"{used[match.session_id]}; not loaded",
                        **key,
                    )
                )
                continue
            used[match.session_id] = osession.session_key
            matches[osession.session_key] = match
    return matches, issues


@dataclass
class Resolution:
    """How OpenF1 car numbers map to APEX drivers in one session."""

    drivers: dict[int, str] = field(default_factory=dict)
    new_entries: list[dict[str, Any]] = field(default_factory=list)
    new_drivers: list[dict[str, Any]] = field(default_factory=list)
    issues: list[QualityIssue] = field(default_factory=list)


@dataclass(frozen=True)
class ReferenceView:
    """Reference data needed to resolve drivers of one session."""

    session_entries: dict[int, tuple[str, str]]
    event_entries: dict[int, set[tuple[str, str]]]
    driver_codes: dict[str, str | None]
    drivers_by_code_and_name: dict[tuple[str, str], list[str]]
    season_teams: dict[str, str] = field(default_factory=dict)
    """Driver -> team of their latest entry this season up to this event."""


def resolve_drivers(
    session: ApexSession, odrivers: Sequence[ODriver], reference: ReferenceView
) -> Resolution:
    """Resolve the car numbers of one session to APEX drivers.

    1. The session's own entries (from results), confirmed by three-letter code.
    2. The car number's entry in another session of the same event.
    3. An existing driver with the same code and family name; the team comes from
       a teammate in this session who has the same OpenF1 team name.
    4. Otherwise a new driver is created from OpenF1 names and reported.

    A driver whose team cannot be established, or whose code contradicts the entry,
    is not resolved; the caller reports every record it then cannot store.
    """
    out = Resolution()
    teams_by_name: dict[str, Counter[str]] = defaultdict(Counter)
    pending: list[ODriver] = []
    key_base = {"session_id": session.session_id}

    def code_ok(driver_id: str, odriver: ODriver) -> bool:
        code = reference.driver_codes.get(driver_id)
        if code and odriver.name_acronym and code != odriver.name_acronym:
            out.issues.append(
                _issue(
                    "driver_code_mismatch",
                    Severity.ERROR,
                    f"car {odriver.driver_number} is {driver_id} ({code}) in APEX but "
                    f"{odriver.name_acronym} in OpenF1; its records are not stored",
                    "session_entry",
                    car_number=odriver.driver_number,
                    **key_base,
                )
            )
            return False
        return True

    for odriver in odrivers:
        car = odriver.driver_number
        if car in reference.session_entries:
            driver_id, team_id = reference.session_entries[car]
        elif len(reference.event_entries.get(car, set())) == 1:
            driver_id, team_id = next(iter(reference.event_entries[car]))
            if not code_ok(driver_id, odriver):
                continue
            out.new_entries.append(
                {
                    "session_id": session.session_id,
                    "driver_id": driver_id,
                    "team_id": team_id,
                    "car_number": car,
                }
            )
        else:
            pending.append(odriver)
            continue
        if car in reference.session_entries and not code_ok(driver_id, odriver):
            continue
        out.drivers[car] = driver_id
        if odriver.team_name:
            teams_by_name[odriver.team_name][team_id] += 1

    # Known drivers first, so their teams can vouch for new drivers' team names.
    pending.sort(key=lambda o: _existing_driver(o, reference) is None)
    for odriver in pending:
        car = odriver.driver_number
        key = {"car_number": car, **key_base}
        existing = _existing_driver(odriver, reference)
        team_votes = teams_by_name.get(odriver.team_name or "", Counter())
        if len(team_votes) == 1:
            pending_team: str | None = next(iter(team_votes))
        elif not team_votes and existing in reference.season_teams:
            pending_team = reference.season_teams[existing]
        else:
            pending_team = None
        if pending_team is None:
            out.issues.append(
                _issue(
                    "unresolved_team",
                    Severity.ERROR,
                    f"car {car} ({odriver.full_name}, team {odriver.team_name!r}): no single "
                    "APEX team for that team name in this session; its records are not stored",
                    "session_entry",
                    **key,
                )
            )
            continue
        resolved = existing or _new_driver(odriver, reference, out, key)
        if resolved is None:
            continue
        if odriver.team_name:
            teams_by_name[odriver.team_name][pending_team] += 1
        out.drivers[car] = resolved
        out.new_entries.append(
            {
                "session_id": session.session_id,
                "driver_id": resolved,
                "team_id": pending_team,
                "car_number": car,
            }
        )
    return out


def _existing_driver(odriver: ODriver, reference: ReferenceView) -> str | None:
    """Find a driver already in APEX.

    Matches the same code and family name or, when the stored driver has no code
    (or the same code), the ID built from the full name.
    """
    if odriver.name_acronym and odriver.last_name:
        found = reference.drivers_by_code_and_name.get(
            (odriver.name_acronym, odriver.last_name.casefold()), []
        )
        if len(found) == 1:
            return found[0]
    if odriver.first_name and odriver.last_name:
        driver_id = slugify(f"{odriver.first_name} {odriver.last_name}")
        if driver_id in reference.driver_codes and reference.driver_codes[driver_id] in (
            None,
            odriver.name_acronym,
        ):
            return driver_id
    return None


def _new_driver(
    odriver: ODriver, reference: ReferenceView, out: Resolution, key: dict[str, Any]
) -> str | None:
    if not (odriver.first_name and odriver.last_name):
        out.issues.append(
            _issue(
                "unresolved_driver",
                Severity.ERROR,
                f"car {odriver.driver_number}: not in APEX and OpenF1 gives no full name; "
                "its records are not stored",
                "session_entry",
                **key,
            )
        )
        return None
    driver_id = slugify(f"{odriver.first_name} {odriver.last_name}")
    if driver_id in reference.driver_codes:
        out.issues.append(
            _issue(
                "driver_id_collision",
                Severity.ERROR,
                f"car {odriver.driver_number} ({odriver.full_name}) would be {driver_id!r}, "
                "which is a different APEX driver; its records are not stored",
                "session_entry",
                **key,
            )
        )
        return None
    code = (
        odriver.name_acronym if odriver.name_acronym and len(odriver.name_acronym) == 3 else None
    )
    try:
        driver = Driver(
            driver_id=driver_id,
            given_name=odriver.first_name.title(),
            family_name=odriver.last_name.title(),
            code=code,
        )
    except ValidationError as exc:
        out.issues.append(
            invalid_record_issue("driver", odriver.model_dump(), exc, ("driver_number",))
        )
        return None
    out.new_drivers.append(model_row(driver))
    out.issues.append(
        _issue(
            "driver_created",
            Severity.WARNING,
            f"car {odriver.driver_number} ({odriver.full_name}) is not in the reference data "
            f"(e.g. a practice-only driver); created {driver_id!r} from OpenF1",
            "driver",
            **key,
        )
    )
    return driver_id


def reference_view(connection: Connection, session: ApexSession) -> ReferenceView:
    """What is needed to resolve the drivers of one session."""
    se = schema.session_entry
    own = {
        int(str(car)): (str(driver), str(team))
        for driver, team, car in connection.execute(
            select(se.c.driver_id, se.c.team_id, se.c.car_number).where(
                se.c.session_id == session.session_id
            )
        )
    }
    event: dict[int, set[tuple[str, str]]] = defaultdict(set)
    query = (
        select(se.c.driver_id, se.c.team_id, se.c.car_number)
        .join(schema.session, schema.session.c.session_id == se.c.session_id)
        .where(schema.session.c.event_id == session.event_id)
    )
    for driver, team, car in connection.execute(query):
        event[int(str(car))].add((str(driver), str(team)))
    codes: dict[str, str | None] = {}
    by_code: dict[tuple[str, str], list[str]] = defaultdict(list)
    d = schema.driver
    for driver_id, code, family in connection.execute(
        select(d.c.driver_id, d.c.code, d.c.family_name)
    ):
        codes[str(driver_id)] = None if code is None else str(code)
        if code:
            by_code[(str(code), str(family).casefold())].append(str(driver_id))
    season_teams: dict[str, str] = {}
    e, s = schema.event, schema.session
    current = select(e.c.year, e.c.round).where(e.c.event_id == session.event_id).subquery()
    query = (
        select(se.c.driver_id, se.c.team_id)
        .join(s, s.c.session_id == se.c.session_id)
        .join(e, e.c.event_id == s.c.event_id)
        .join(current, (e.c.year == current.c.year) & (e.c.round <= current.c.round))
        .order_by(e.c.round, s.c.start_utc.nulls_first())
    )
    for driver, team in connection.execute(query):
        season_teams[str(driver)] = str(team)  # later rows win: latest entry
    return ReferenceView(own, dict(event), codes, dict(by_code), season_teams)


@dataclass
class SessionData:
    """Everything fetched for one session, still in provider types."""

    drivers: list[ODriver]
    results: list[OSessionResult]
    laps: list[OLap]
    stints: list[OStint]
    pits: list[OPit]
    weather: list[OWeather]
    race_control: list[ORaceControl]
    grid: list[OStartingGrid]
    issues: list[QualityIssue]


def fetch_session(
    client: OpenF1Client, osession: OSession, session_type: SessionType
) -> SessionData:
    """Fetch every endpoint for a session and validate the records."""
    issues: list[QualityIssue] = []

    def get[M: BaseModel](endpoint: str, model: type[M]) -> list[M]:
        records = client.records(endpoint, session_key=osession.session_key).items
        valid, problems = validate_records(model, records, endpoint, _KEYS)
        issues.extend(problems)
        return valid

    return SessionData(
        drivers=get("drivers", ODriver),
        results=get("session_result", OSessionResult),
        laps=get("laps", OLap),
        stints=get("stints", OStint),
        pits=get("pit", OPit),
        weather=get("weather", OWeather),
        race_control=get("race_control", ORaceControl),
        grid=get("starting_grid", OStartingGrid) if session_type in GRID_SESSIONS else [],
        issues=issues,
    )


def _pits_on_their_laps(
    session_id: str, data: SessionData
) -> tuple[list[OPit], list[QualityIssue]]:
    """Race stops with the lap their time proves (:func:`apex.domain.pit_laps.pit_lap`)."""
    if not session_id.endswith(("-R", "-S")):
        return data.pits, []
    laps: dict[int, dict[int, tuple[datetime | None, bool | None]]] = defaultdict(dict)
    for lap in data.laps:
        laps[lap.driver_number][lap.lap_number] = (lap.date_start, lap.is_pit_out_lap)
    pits, issues = [], []
    for stop in data.pits:
        found = pit_lap(stop.lap_number, stop.date, laps[stop.driver_number])
        if found != stop.lap_number:
            issues.append(
                _issue(
                    "pit_lap_corrected",
                    Severity.WARNING,
                    f"stop at {stop.date.isoformat()} given on lap {stop.lap_number}; its "
                    f"time proves lap {found}",
                    "pit_stop",
                    session_id=session_id,
                    car_number=stop.driver_number,
                )
            )
            stop = stop.model_copy(update={"lap_number": found})
        pits.append(stop)
    return pits, issues


def build_rows(
    session_id: str, data: SessionData, drivers: dict[int, str]
) -> tuple[dict[str, KeyedRows], list[QualityIssue]]:
    """Translate validated records into rows, reporting every record not stored."""
    tables = {
        "session_result": KeyedRows(schema.session_result),
        "starting_grid": KeyedRows(schema.starting_grid),
        "lap": KeyedRows(schema.lap),
        "stint": KeyedRows(schema.stint),
        "pit_stop": KeyedRows(schema.pit_stop),
        "weather_sample": KeyedRows(schema.weather_sample),
        "race_control_message": KeyedRows(schema.race_control_message),
    }
    issues: list[QualityIssue] = []
    unresolved: Counter[tuple[str, int]] = Counter()

    def per_driver[R](
        name: str, records: Iterable[R], car: Callable[[R], int], make: Callable[[R, str], Any]
    ) -> None:
        for record in records:
            driver_id = drivers.get(car(record))
            if driver_id is None:
                unresolved[(name, car(record))] += 1
                continue
            try:
                value = make(record, driver_id)
            except ValidationError as exc:
                dumped = record.model_dump() if isinstance(record, BaseModel) else {}
                issues.append(invalid_record_issue(name, dumped, exc, _KEYS))
                continue
            if hasattr(value, "issues"):
                issues.extend(value.issues)
                value = value.value
            tables[name].add(model_row(value))

    per_driver(
        "session_result",
        data.results,
        lambda r: r.driver_number,
        lambda r, d: to_result(r, session_id, d),
    )
    per_driver(
        "starting_grid",
        data.grid,
        lambda r: r.driver_number,
        lambda r, d: to_grid(r, session_id, d),
    )
    per_driver("lap", data.laps, lambda r: r.driver_number, lambda r, d: to_lap(r, session_id, d))
    per_driver(
        "stint", data.stints, lambda r: r.driver_number, lambda r, d: to_stint(r, session_id, d)
    )
    pits, moved = _pits_on_their_laps(session_id, data)
    issues.extend(moved)
    per_driver("pit_stop", pits, lambda r: r.driver_number, lambda r, d: to_pit(r, session_id, d))
    for weather in data.weather:
        try:
            tables["weather_sample"].add(model_row(to_weather(weather, session_id)))
        except ValidationError as exc:
            issues.append(invalid_record_issue("weather", weather.model_dump(), exc, _KEYS))
    for message in data.race_control:
        driver_id = drivers.get(message.driver_number) if message.driver_number else None
        try:
            translated = to_race_control(message, session_id, driver_id)
        except ValidationError as exc:
            issues.append(invalid_record_issue("race_control", message.model_dump(), exc, _KEYS))
            continue
        tables["race_control_message"].add(
            {"message_id": translated.message_id, **model_row(translated)}
        )
    early = sum(message.lap_number == 0 for message in data.race_control)
    if early:
        issues.append(
            _issue(
                "message_before_lap_one",
                Severity.INFO,
                f"{early} race_control records have lap 0 (before the first lap); "
                "stored without a lap",
                "race_control_message",
                session_id=session_id,
            )
        )
    unknown = sorted({m.message for m in data.race_control if is_unknown(m.category, m.message)})
    if unknown:
        issues.append(
            _issue(
                "unknown_safety_car_message",
                Severity.WARNING,
                "safety-car messages in an unknown wording change no track status: "
                + "; ".join(unknown),
                "race_control_message",
                session_id=session_id,
            )
        )
    for (name, car), count in sorted(unresolved.items()):
        issues.append(
            _issue(
                "records_without_driver",
                Severity.ERROR,
                f"{count} {name} records for car {car} not stored: driver not resolved",
                name,
                session_id=session_id,
                car_number=car,
            )
        )
    for name, rows in tables.items():
        if rows.duplicates:
            issues.append(
                _issue(
                    "duplicate_records",
                    Severity.INFO,
                    f"{rows.duplicates} identical duplicate {name} records ignored",
                    name,
                    session_id=session_id,
                )
            )
        if rows.conflicts:
            issues.append(
                _issue(
                    "conflicting_duplicates",
                    Severity.ERROR,
                    f"{rows.conflicts} {name} records share a key with different values; "
                    "the first was kept",
                    name,
                    session_id=session_id,
                )
            )
    return tables, issues


CORROBORATION_WINDOW = (timedelta(minutes=10), timedelta(hours=2))
"""The first lap must start within (before, after) OpenF1's session start for that
start to be taken as the real one."""


def start_is_corroborated(start: datetime, first_lap_utc: datetime | None) -> bool:
    """True when the session's first lap began close after ``start``."""
    if first_lap_utc is None:
        return False
    before, after = CORROBORATION_WINDOW
    return start - before <= first_lap_utc <= start + after


def _update_session(
    connection: Connection,
    session: ApexSession,
    osession: OSession,
    has_timing: bool,
    first_lap_utc: datetime | None,
    recorder: RunRecorder,
) -> list[QualityIssue]:
    """Confirm lifecycle and set the start time by the precedence rule (F5).

    A missing start is filled from OpenF1. A different stored start is replaced
    only when OpenF1's start is backed by its own first-lap timestamp; the
    replacement is marked ``start_utc_source = openf1`` so the Jolpica reference
    pipeline keeps it. Otherwise the difference is reported and the stored value
    kept.
    """
    issues: list[QualityIssue] = []
    values: dict[str, Any] = {}
    key = {"session_id": session.session_id}
    if osession.is_cancelled:
        if session.lifecycle == SessionLifecycle.COMPLETED.value:
            issues.append(
                _issue(
                    "cancelled_but_completed",
                    Severity.ERROR,
                    "OpenF1 marks the session cancelled but results exist; unchanged",
                    **key,
                )
            )
        elif session.lifecycle != SessionLifecycle.CANCELLED.value:
            values["lifecycle"] = SessionLifecycle.CANCELLED.value
    elif has_timing and session.lifecycle != SessionLifecycle.COMPLETED.value:
        values["lifecycle"] = SessionLifecycle.COMPLETED.value
    new_start = osession.date_start
    if session.start_utc is None:
        if session.scheduled_date in (None, new_start.date()):
            values["start_utc"] = new_start
            values["start_utc_source"] = PROVIDER.value
            if session.scheduled_date is None:
                values["scheduled_date"] = new_start.date()
    elif abs(session.start_utc - new_start) > START_DIFF_TOLERANCE:
        large = abs(session.start_utc - new_start) > MATCH_TOLERANCE
        if start_is_corroborated(new_start, first_lap_utc):
            values["start_utc"] = new_start
            values["scheduled_date"] = new_start.date()
            values["start_utc_source"] = PROVIDER.value
            issues.append(
                _issue(
                    "start_time_corrected",
                    Severity.WARNING if large else Severity.INFO,
                    f"start {session.start_utc.isoformat()} replaced by OpenF1's "
                    f"{new_start.isoformat()}, backed by the first lap at "
                    f"{first_lap_utc.isoformat() if first_lap_utc else '?'}",
                    **key,
                )
            )
        else:
            issues.append(
                _issue(
                    "start_time_differs",
                    Severity.WARNING if large else Severity.INFO,
                    f"OpenF1 start {new_start.isoformat()} differs from stored "
                    f"{session.start_utc.isoformat()} and is not backed by a first lap; "
                    "stored value kept",
                    **key,
                )
            )
    if values:
        connection.execute(
            update(schema.session)
            .where(schema.session.c.session_id == session.session_id)
            .values(
                **values,
                source_provider=PROVIDER.value,
                ingestion_run_id=recorder.run_id,
                updated_at=func.now(),
            )
        )
        recorder.stats["session_updated"] += 1
        if "start_utc" in values and session.session_type is SessionType.R:
            connection.execute(
                update(schema.event)
                .where(schema.event.c.event_id == session.event_id)
                .values(
                    race_start_utc=values["start_utc"],
                    source_provider=PROVIDER.value,
                    ingestion_run_id=recorder.run_id,
                    updated_at=func.now(),
                )
            )
            recorder.stats["event_updated"] += 1
        for column, value in values.items():
            if column in {"start_utc_source", "scheduled_date"}:
                continue
            if column == "start_utc" and session.start_utc is not None:
                continue  # reported as start_time_corrected
            issues.append(
                _issue(
                    "session_confirmed",
                    Severity.INFO,
                    f"{column} set to {value!s} from OpenF1",
                    **key,
                )
            )
    return issues


_WRITE_ORDER = (
    "session_result",
    "starting_grid",
    "lap",
    "stint",
    "pit_stop",
    "weather_sample",
    "race_control_message",
)


def _write_session(
    engine: Engine,
    session: ApexSession,
    osession: OSession,
    data: SessionData,
    recorder: RunRecorder,
) -> list[QualityIssue]:
    issues = list(data.issues)
    with engine.begin() as connection:
        reference = reference_view(connection, session)
        resolution = resolve_drivers(session, data.drivers, reference)
        issues += resolution.issues
        if resolution.new_drivers:
            result = upsert_rows(
                connection,
                schema.driver,
                resolution.new_drivers,
                run_id=recorder.run_id,
                provider=PROVIDER,
            )
            recorder.stats["driver_inserted"] += result.inserted
        entries = []
        for row in resolution.new_entries:
            try:
                entries.append(model_row(SessionEntry.model_validate(row)))
            except ValidationError as exc:
                issues.append(invalid_record_issue("session_entry", row, exc, row.keys()))
        result = upsert_rows(
            connection, schema.session_entry, entries, run_id=recorder.run_id, provider=PROVIDER
        )
        recorder.stats["session_entry_inserted"] += result.inserted
        issues += change_issues(result)
        tables, problems = build_rows(session.session_id, data, resolution.drivers)
        issues += problems
        for name in _WRITE_ORDER:
            rows = tables[name]
            result = upsert_rows(
                connection,
                rows.table,
                list(rows.rows.values()),
                run_id=recorder.run_id,
                provider=PROVIDER,
            )
            recorder.stats[f"{name}_inserted"] += result.inserted
            recorder.stats[f"{name}_updated"] += result.updated
            recorder.stats[f"{name}_unchanged"] += result.unchanged
            issues += change_issues(result)
            stale = count_stale_rows(connection, rows.table, session.session_id, set(rows.rows))
            if stale:
                issues.append(
                    _issue(
                        "row_missing_upstream",
                        Severity.WARNING,
                        f"{stale} stored {name} rows are no longer returned by OpenF1; kept",
                        name,
                        session_id=session.session_id,
                    )
                )
        has_timing = bool(tables["lap"].rows or tables["session_result"].rows)
        lap_starts = [row["start_utc"] for row in tables["lap"].rows.values() if row["start_utc"]]
        issues += _update_session(
            connection,
            session,
            osession,
            has_timing,
            min(lap_starts, default=None),
            recorder,
        )
        inserted, conflicts = register_ids(
            connection,
            PROVIDER,
            [("session", str(osession.session_key), session.session_id)],
            run_id=recorder.run_id,
        )
        recorder.stats["source_ids_inserted"] += inserted
        for conflict in conflicts:
            issues.append(
                _issue(
                    "id_mapping_conflict",
                    Severity.ERROR,
                    f"already mapped to {conflict.existing_apex_id!r}",
                    openf1_session_key=osession.session_key,
                )
            )
    return issues


def load_schedule(engine: Engine, year: int) -> list[ApexSession]:
    """The APEX sessions of a season."""
    s, e = schema.session, schema.event
    query = (
        select(
            s.c.session_id,
            s.c.event_id,
            s.c.session_type,
            s.c.lifecycle,
            s.c.scheduled_date,
            s.c.start_utc,
        )
        .join(e, e.c.event_id == s.c.event_id)
        .where(e.c.year == year)
    )
    with engine.connect() as connection:
        return [
            ApexSession(
                session_id=str(row.session_id),
                event_id=str(row.event_id),
                session_type=SessionType(str(row.session_type)),
                lifecycle=str(row.lifecycle),
                scheduled_date=row.scheduled_date,
                start_utc=row.start_utc if isinstance(row.start_utc, datetime) else None,
            )
            for row in connection.execute(query)
        ]


def ingest_openf1_timing(
    *,
    engine: Engine,
    http: PoliteHttpClient,
    raw_root: Path,
    config: OpenF1IngestConfig,
    clock: Clock,
) -> IngestSummary:
    """Run the timing ingestion.

    Args:
        engine: Database engine (schema current; Jolpica reference data loaded).
        http: Rate-limited HTTP client for OpenF1.
        raw_root: Root directory of the raw store.
        config: Seasons and options.
        clock: Clock.

    Returns:
        Run summary.
    """
    params: dict[str, Any] = {"seasons": list(config.seasons), "refresh": config.refresh}
    if config.event_ids:
        params["event_ids"] = sorted(config.event_ids)
    session_end: dict[str, datetime] = {}

    def is_fresh(path: str, query: dict[str, str], fetched_at: datetime) -> bool:
        end = session_end.get(query.get("session_key", ""))
        if end is not None and fetched_at >= end + SETTLE_TIME:
            return True
        if path == "sessions" and int(query.get("year", "0")) < clock.now().year:
            return True
        return fetched_at + SESSION_LIST_MAX_AGE > clock.now()

    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        fetch = CachingFetcher(
            http=http,
            store=RawStore(engine, raw_root),
            recorder=recorder,
            clock=clock,
            provider=PROVIDER,
            licence_note=LICENCE_NOTE,
            is_fresh=is_fresh,
            refresh=config.refresh,
            accept_status=frozenset({404}),
        )
        client = OpenF1Client(fetch)
        for year in config.seasons:
            schedule = load_schedule(engine, year)
            if not schedule:
                recorder.record_issues(
                    [
                        _issue(
                            "reference_data_missing",
                            Severity.ERROR,
                            "no APEX sessions for this season; run `apex ingest jolpica` first",
                            "season",
                            season=year,
                        )
                    ]
                )
                continue
            try:
                records = client.records("sessions", year=year).items
            except (HttpFetchError, OpenF1Error) as exc:
                recorder.record_issues(
                    [
                        _issue(
                            "fetch_failed",
                            Severity.ERROR,
                            f"session list: {exc}",
                            "season",
                            season=year,
                        )
                    ]
                )
                continue
            osessions, problems = validate_records(OSession, records, "session", _KEYS)
            recorder.record_issues(problems)
            matches, problems = match_sessions(osessions, schedule)
            recorder.record_issues(problems)
            for osession in sorted(osessions, key=lambda o: o.date_start):
                session = matches.get(osession.session_key)
                if session is None:
                    continue
                if config.event_ids and session.event_id not in config.event_ids:
                    continue
                end = osession.date_end or osession.date_start + timedelta(hours=3)
                if end + LIVE_MARGIN > clock.now():
                    recorder.stats["sessions_not_finished"] += 1
                    continue
                session_end[str(osession.session_key)] = end
                logger.info("loading %s (OpenF1 %d)", session.session_id, osession.session_key)
                try:
                    data = fetch_session(client, osession, session.session_type)
                except (HttpFetchError, OpenF1Error) as exc:
                    recorder.record_issues(
                        [
                            _issue(
                                "fetch_failed",
                                Severity.ERROR,
                                f"not loaded: {exc}",
                                session_id=session.session_id,
                            )
                        ]
                    )
                    continue
                recorder.record_issues(_write_session(engine, session, osession, data, recorder))
                recorder.stats["sessions_loaded"] += 1
    assert recorder.status is not None
    return IngestSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value,
        stats=dict(recorder.stats),
        issues=dict(recorder.issue_counts),
    )


__all__ = [
    "PIPELINE",
    "ApexSession",
    "IngestSummary",
    "OpenF1IngestConfig",
    "fetch_session",
    "ingest_openf1_timing",
    "load_schedule",
    "match_sessions",
    "reference_view",
    "resolve_drivers",
]
