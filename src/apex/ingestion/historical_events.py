"""Historical event generation: stored OpenF1 timing -> canonical replay events.

For each selected session with OpenF1 timing (2023 onwards; decision H1) this reads
the ``timing`` tables, builds canonical events (``mode=replay``), checks them and
stores them in ``live.event_log`` with a per-session manifest in
``live.event_log_session``. Re-running with unchanged timing writes nothing; a
session whose generated events would differ from the stored ones is reported and
left alone unless ``refresh`` is set.

Placement in time (decision H2). ``event_time_utc`` is when it happened on track;
``available_at_utc`` is the earliest moment it was knowable. Live publication
latency (a few seconds) is not modelled. Values are converted, never filled in:
a missing value is an explicit unknown.

* **Lap completed:** lap start + lap time. Without a lap time, the start of the
  driver's next lap if that lap is not an out-lap (the car ran on, so the next
  start is this lap's end); otherwise the lap is not placed and is counted.
* **Pit exit:** the stored pit time. OpenF1's pit time is the pit-lane exit: in
  every 2024 race, pit time minus pit-lane time falls a fixed, circuit-specific
  1-24 s before the in-lap's line crossing, which only fits an exit time.
  **Pit entry:** exit minus pit-lane time, flagged ``estimated``; none when the
  pit-lane time is missing.
* **Stint started:** the driver's first lap start for a stint from lap 1;
  otherwise the exit of the pit stop on the lap before the stint (the new set is
  visible by then). Without either, the start of the stint's first lap or the
  session start, flagged ``estimated``.
  In races and sprints a stint that OpenF1 dates one lap early is moved to its out-lap
  and flagged ``stint_lap_corrected`` (:mod:`apex.domain.stints`); the source value
  stays in ``timing.stint``. A first lap that no out-lap supports is kept and counted.
  Of stints that begin at the same moment only the last is an event: the car did no
  lap on the others, and equal times would leave their order to chance.
* **Race control, weather:** their published times.
* **Penalty issued, penalty served:** read from the stewards' race-control messages, at
  the message's time (:mod:`apex.domain.penalties`). The car is matched by race number in
  the session's entry list. OpenF1 publishes "penalty served" messages from 2025 only, so
  before that an unserved penalty in the state means "not known to be served".
* **Car retired** (race and sprint ``dnf``/``dns``): happened no earlier than the
  last completed lap, and was knowable once the car failed to complete another
  lap in its last lap time. Both flagged ``estimated``. A car with no completed
  lap is placed at the session start.

Session status and track status are not generated: the race-state reducer derives
them from race-control messages, the same way in live and replay.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, exists, func, insert, select, union_all

from apex.core.clock import Clock
from apex.domain.enums import (
    EventMode,
    NominalCompound,
    Provider,
    QualityFlag,
    SessionType,
    UnknownReason,
)
from apex.domain.events import EventEnvelope, Payload, SourceRef, make_event
from apex.domain.events import payloads as p
from apex.domain.penalties import PenaltyMessage, mentions_unread_penalty, parse_penalty
from apex.domain.quality import QualityIssue, Severity
from apex.domain.stints import StintLap, StintSpan, spans_of_cars
from apex.ingestion.runs import RunRecorder
from apex.storage import schema
from apex.storage.repositories.event_log import (
    delete_session_events,
    event_row,
    events_sha256,
    insert_events,
)

logger = logging.getLogger(__name__)

PIPELINE = "historical_events"
GENERATOR = "historical_events"
# 2: penalties are read from race-control messages (decision C1).
# 3: stints dated one lap early begin on their out-lap (decision X9).
GENERATOR_VERSION = 3
"""Version of the placement and conversion rules. A change regenerates on refresh."""

PROVIDER = Provider.OPENF1
RETIREMENT_SESSIONS = frozenset({SessionType.R, SessionType.S})
_ESTIMATED = frozenset({QualityFlag.ESTIMATED})
_CORRECTED = frozenset({QualityFlag.STINT_LAP_CORRECTED})
_NOT_PROVIDED = UnknownReason.NOT_PROVIDED_BY_SOURCE
_MISSING = UnknownReason.MISSING_IN_SOURCE_RECORD
_INVALID = UnknownReason.INVALID_SOURCE_VALUE


@dataclass(frozen=True)
class EventBuildConfig:
    """Which sessions to generate.

    Attributes:
        seasons: Seasons.
        event_ids: Restrict to these events (``None`` = all).
        session_types: Restrict to these session types (``None`` = all).
        refresh: Replace stored events that differ from a new generation.
    """

    seasons: tuple[int, ...]
    event_ids: frozenset[str] | None = None
    session_types: frozenset[SessionType] | None = None
    refresh: bool = False


@dataclass(frozen=True)
class EventBuildSummary:
    """Outcome of a run."""

    run_id: str
    status: str
    stats: dict[str, int]
    issues: dict[str, int] = field(default_factory=dict)


@dataclass
class GeneratedSession:
    """Events generated for one session, with what could not be generated.

    Attributes:
        session_id: Session.
        events: Events, unique by ID.
        counts: Events per type.
        findings: Rows not turned into events, or turned into estimated ones, by
            reason.
    """

    session_id: str
    events: list[EventEnvelope] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)
    findings: Counter[str] = field(default_factory=Counter)


# ----------------------------------------------------------------- generation


class _Builder:
    """Builds the events of one session."""

    def __init__(self, session_id: str, ingest_time: datetime, mode: EventMode) -> None:
        self.out = GeneratedSession(session_id)
        self._ingest_time = ingest_time
        self._mode = mode

    def add(
        self,
        payload_factory: Any,
        *,
        endpoint: str,
        at: datetime,
        available_at: datetime | None = None,
        driver_id: str | None = None,
        lap: int | None = None,
        record_ref: str | None = None,
        quality: frozenset[QualityFlag] = frozenset(),
        finding: str,
    ) -> None:
        """Build and keep one event; a row that cannot be one is counted."""
        try:
            payload: Payload = payload_factory()
            event = make_event(
                payload,
                session_id=self.out.session_id,
                event_time_utc=at,
                available_at_utc=available_at or at,
                ingest_time_utc=self._ingest_time,
                source=SourceRef(provider=PROVIDER, endpoint=endpoint, record_ref=record_ref),
                mode=self._mode,
                driver_id=driver_id,
                lap=lap,
                quality=quality,
            )
        except (ValidationError, ValueError) as error:
            logger.debug("%s %s not converted: %s", self.out.session_id, finding, error)
            self.out.findings[f"{finding}_invalid"] += 1
            return
        self.out.events.append(event)


def _ms(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * 1000)


def _value(value: Any, reason: UnknownReason, unknown: dict[str, UnknownReason], name: str) -> Any:
    if value is None:
        unknown[name] = reason
    return value


def _rows(connection: Connection, table: Any, session_id: str, *order: str) -> list[Any]:
    query = select(table).where(
        table.c.session_id == session_id, table.c.source_provider == PROVIDER.value
    )
    return list(connection.execute(query.order_by(*(table.c[c] for c in order))).mappings())


def generate_session_events(
    connection: Connection, session_id: str, ingest_time: datetime
) -> GeneratedSession:
    """Generate the canonical events of one session from its stored OpenF1 timing.

    Args:
        connection: Open connection.
        session_id: Session.
        ingest_time: ``ingest_time_utc`` for the events.

    Returns:
        The events and findings.
    """
    session = connection.execute(
        select(schema.session.c.session_type, schema.session.c.start_utc).where(
            schema.session.c.session_id == session_id
        )
    ).one()

    def rows(table: Any, *order: str) -> list[Any]:
        return _rows(connection, table, session_id, *order)

    race_control = rows(schema.race_control_message, "time_utc", "message_id")
    is_race = SessionType(session.session_type) in RETIREMENT_SESSIONS
    timing = TimingRows(
        is_race=is_race,
        session_start=session_start(race_control, session.start_utc),
        car_numbers=car_numbers(connection, session_id),
        race_control=race_control,
        laps=rows(schema.lap, "driver_id", "lap_number"),
        pits=rows(schema.pit_stop, "driver_id", "time_utc"),
        stints=rows(schema.stint, "driver_id", "stint_number"),
        weather=rows(schema.weather_sample, "time_utc"),
        results=rows(schema.session_result, "driver_id") if is_race else [],
    )
    return events_from_rows(session_id, timing, ingest_time)


@dataclass(frozen=True)
class TimingRows:
    """Rows of the ``timing`` tables of one session, or of a part of it.

    Attributes:
        is_race: Race or sprint: cars retire, and an out-lap follows a stop.
        session_start: When the session started (:func:`session_start`).
        car_numbers: Race number -> driver.
        race_control, laps, pits, stints, weather: Rows in the order of their keys.
        results: Classification rows; empty for sessions without retirements.
    """

    is_race: bool
    session_start: datetime | None
    car_numbers: Mapping[int, str]
    race_control: Sequence[Any] = ()
    laps: Sequence[Any] = ()
    pits: Sequence[Any] = ()
    stints: Sequence[Any] = ()
    weather: Sequence[Any] = ()
    results: Sequence[Any] = ()


def session_start(race_control: Iterable[Any], scheduled: datetime | None) -> datetime | None:
    """When race control started the session, else its scheduled start."""
    for row in race_control:
        if (
            row["category"] == "SessionStatus"
            and row["message"].strip().upper() == "SESSION STARTED"
        ):
            started: datetime = row["time_utc"]
            return started
    return scheduled


def events_from_rows(
    session_id: str, rows: TimingRows, ingest_time: datetime, mode: EventMode = EventMode.REPLAY
) -> GeneratedSession:
    """Turn timing rows into canonical events: one conversion for history and live data."""
    builder = _Builder(session_id, ingest_time, mode)
    laps, pits = list(rows.laps), list(rows.pits)
    _race_control_events(builder, list(rows.race_control))
    _penalty_events(builder, list(rows.race_control), dict(rows.car_numbers))
    lap_end = _lap_events(builder, laps)
    _pit_events(builder, pits)
    spans = spans_of_cars(rows.stints, rows.laps, rows.pits) if rows.is_race else {}
    _stint_events(builder, rows, spans)
    _weather_events(builder, list(rows.weather))
    _retirement_events(builder, list(rows.results), lap_end, laps, rows.session_start)
    return _unique(builder.out)


def _race_control_events(builder: _Builder, rows: list[Any]) -> None:
    for row in rows:
        if not row["category"]:
            builder.out.findings["race_control_without_category"] += 1
            continue
        sector = row["sector"] if row["sector"] is not None and row["sector"] >= 1 else None
        builder.add(
            lambda row=row, sector=sector: p.RaceControlMessage(
                category=row["category"],
                message=row["message"],
                flag=row["flag"],
                scope=row["scope"],
                sector=sector,
                driver_ids=(row["driver_id"],) if row["driver_id"] else (),
            ),
            endpoint="race_control",
            at=row["time_utc"],
            lap=row["lap_number"],
            record_ref=str(row["message_id"]),
            finding="race_control",
        )


def car_numbers(connection: Connection, session_id: str) -> dict[int, str]:
    """Race number -> driver of the session's entries."""
    entry = schema.session_entry
    query = select(entry.c.car_number, entry.c.driver_id).where(
        entry.c.session_id == session_id, entry.c.car_number.is_not(None)
    )
    return {int(row.car_number): str(row.driver_id) for row in connection.execute(query)}


def _penalty_payload(penalty: PenaltyMessage, message: str) -> Payload:
    if penalty.served:
        return p.PenaltyServed(penalty_type=penalty.penalty_type)
    unknown: dict[str, UnknownReason] = {}
    return p.PenaltyIssued(
        penalty_type=penalty.penalty_type,
        seconds=penalty.seconds,
        reason=_value(penalty.reason, _MISSING, unknown, "reason"),
        source_message=message,
        unknown_reasons=unknown,
    )


def _penalty_events(builder: _Builder, rows: list[Any], drivers: dict[int, str]) -> None:
    """Emit the penalties that race-control messages issue or report as served."""
    for row in rows:
        penalty = parse_penalty(row["message"])
        if penalty is None:
            if mentions_unread_penalty(row["message"]):
                builder.out.findings["penalty_not_read"] += 1
            continue
        driver_id = drivers.get(penalty.car_number)
        if driver_id is None:
            builder.out.findings["penalty_unknown_car"] += 1
            continue
        builder.add(
            partial(_penalty_payload, penalty, row["message"]),
            endpoint="race_control",
            at=row["time_utc"],
            driver_id=driver_id,
            lap=row["lap_number"],
            record_ref=str(row["message_id"]),
            finding="penalty",
        )


def _lap_events(builder: _Builder, laps: list[Any]) -> dict[tuple[str, int], datetime]:
    """Emit lap completions; return each placed lap's completion time."""
    by_key = {(r["driver_id"], r["lap_number"]): r for r in laps}
    ends: dict[tuple[str, int], datetime] = {}
    for row in laps:
        driver, number = row["driver_id"], row["lap_number"]
        lap_ms = _ms(row["lap_time_s"])
        following = by_key.get((driver, number + 1))
        if row["start_utc"] is not None and lap_ms is not None:
            end = row["start_utc"] + timedelta(milliseconds=lap_ms)
        elif (
            following is not None
            and following["start_utc"] is not None
            and following["is_pit_out_lap"] is False
        ):
            end = following["start_utc"]
        else:
            builder.out.findings["lap_not_placed_in_time"] += 1
            continue

        def payload(row: Any = row, lap_ms: int | None = lap_ms) -> p.LapCompleted:
            unknown: dict[str, UnknownReason] = {
                "is_pit_in_lap": _NOT_PROVIDED,
                "deleted": _NOT_PROVIDED,
            }
            return p.LapCompleted(
                lap_time_ms=_value(lap_ms, _MISSING, unknown, "lap_time_ms"),
                sector_1_ms=_value(_ms(row["sector1_s"]), _MISSING, unknown, "sector_1_ms"),
                sector_2_ms=_value(_ms(row["sector2_s"]), _MISSING, unknown, "sector_2_ms"),
                sector_3_ms=_value(_ms(row["sector3_s"]), _MISSING, unknown, "sector_3_ms"),
                is_pit_in_lap=None,
                is_pit_out_lap=_value(row["is_pit_out_lap"], _MISSING, unknown, "is_pit_out_lap"),
                deleted=None,
                position=_value(row["position"], _NOT_PROVIDED, unknown, "position"),
                unknown_reasons=unknown,
            )

        before = len(builder.out.events)
        builder.add(payload, endpoint="laps", at=end, driver_id=driver, lap=number, finding="lap")
        if len(builder.out.events) > before:
            ends[(driver, number)] = end
    return ends


def _pit_events(builder: _Builder, pits: list[Any]) -> None:
    for row in pits:
        lane_ms = _ms(row["lane_s"])
        exit_at = row["time_utc"]
        if lane_ms is not None and lane_ms > 0:
            builder.add(
                p.PitEntry,
                endpoint="pit",
                at=exit_at - timedelta(milliseconds=lane_ms),
                driver_id=row["driver_id"],
                lap=row["lap_number"],
                quality=_ESTIMATED,
                finding="pit_entry",
            )
        else:
            builder.out.findings["pit_entry_unknown"] += 1

        def payload(row: Any = row, lane_ms: int | None = lane_ms) -> p.PitExit:
            unknown: dict[str, UnknownReason] = {}
            return p.PitExit(
                pit_lane_duration_ms=_value(
                    lane_ms if lane_ms else None, _MISSING, unknown, "pit_lane_duration_ms"
                ),
                stationary_duration_ms=_value(
                    _ms(row["stationary_s"]) or None,
                    _NOT_PROVIDED,
                    unknown,
                    "stationary_duration_ms",
                ),
                unknown_reasons=unknown,
            )

        builder.add(
            payload,
            endpoint="pit",
            at=exit_at,
            driver_id=row["driver_id"],
            lap=row["lap_number"],
            finding="pit_exit",
        )


def _stint_events(
    builder: _Builder, rows: TimingRows, spans: Mapping[tuple[str, str, int], StintSpan]
) -> None:
    """Emit the stint starts. ``spans`` is empty outside races: the source's laps are used."""
    lap_start = {(r["driver_id"], r["lap_number"]): r["start_utc"] for r in rows.laps}
    pit_exit: dict[tuple[str, int], datetime] = {}
    for row in rows.pits:
        if row["lap_number"] is not None:
            pit_exit.setdefault((row["driver_id"], row["lap_number"]), row["time_utc"])
    placed: list[tuple[Any, int, datetime, frozenset[QualityFlag]]] = []
    for row in rows.stints:
        driver, first = row["driver_id"], row["lap_start"]
        quality: frozenset[QualityFlag] = frozenset()
        span = spans.get((row["session_id"], driver, row["stint_number"]))
        if span is not None:
            first = span.first
            if span.status is StintLap.CORRECTED:
                quality = _CORRECTED
            if span.status is not StintLap.GIVEN:
                builder.out.findings[f"stint_lap_{span.status.value}"] += 1
        if first is None:
            builder.out.findings["stint_without_start_lap"] += 1
            continue
        at = lap_start.get((driver, first)) if first == 1 else pit_exit.get((driver, first - 1))
        if at is None:
            at = lap_start.get((driver, first)) or (rows.session_start if first == 1 else None)
            quality |= _ESTIMATED
            if at is None:
                builder.out.findings["stint_not_placed_in_time"] += 1
                continue
            builder.out.findings["stint_start_estimated"] += 1
        placed.append((row, first, at, quality))
    if rows.is_race:
        latest = {(entry[0]["driver_id"], entry[2]): entry for entry in placed}
        if len(latest) < len(placed):
            builder.out.findings["stint_superseded"] += len(placed) - len(latest)
            placed = list(latest.values())
    for row, first, at, quality in placed:
        builder.add(
            partial(_stint_payload, row),
            endpoint="stints",
            at=at,
            driver_id=row["driver_id"],
            lap=first,
            quality=quality,
            finding="stint",
        )


def _stint_payload(row: Any) -> p.StintStarted:
    unknown: dict[str, UnknownReason] = {"is_new_set": _NOT_PROVIDED}
    compound = row["compound"]
    if compound is None:
        unknown["compound"] = _INVALID if row["compound_raw"] else _MISSING
    return p.StintStarted(
        stint_number=row["stint_number"],
        compound=NominalCompound(compound) if compound else None,
        raw_compound=_value(row["compound_raw"], _MISSING, unknown, "raw_compound"),
        tyre_age_laps_at_start=_value(
            row["tyre_age_at_start"], _MISSING, unknown, "tyre_age_laps_at_start"
        ),
        is_new_set=None,
        unknown_reasons=unknown,
    )


def _in_range(value: float | None, low: float, high: float) -> bool:
    return value is None or low <= value <= high


def _weather_events(builder: _Builder, rows: list[Any]) -> None:
    for row in rows:

        def payload(row: Any = row) -> p.WeatherObserved:
            unknown: dict[str, UnknownReason] = {}
            values: dict[str, Any] = {
                "air_temp_c": row["air_temp_c"],
                "track_temp_c": row["track_temp_c"],
                "humidity_pct": row["humidity_pct"],
                "pressure_hpa": row["pressure_mbar"],  # 1 mbar = 1 hPa
                "rainfall": {0: False, 1: True}.get(row["rainfall"])
                if row["rainfall"] is not None
                else None,
                "wind_speed_mps": row["wind_speed_ms"],
                "wind_direction_deg": None
                if row["wind_direction_deg"] is None
                else float(row["wind_direction_deg"]),
            }
            checks = {
                "humidity_pct": _in_range(values["humidity_pct"], 0, 100),
                "pressure_hpa": values["pressure_hpa"] is None or values["pressure_hpa"] > 0,
                "wind_speed_mps": _in_range(values["wind_speed_mps"], 0, float("inf")),
                "wind_direction_deg": _in_range(values["wind_direction_deg"], 0, 360),
            }
            for name, ok in checks.items():
                if not ok:
                    values[name] = None
                    unknown[name] = _INVALID
                    builder.out.findings[f"weather_{name}_invalid"] += 1
            if row["rainfall"] is not None and values["rainfall"] is None:
                unknown["rainfall"] = _INVALID
                builder.out.findings["weather_rainfall_invalid"] += 1
            for name, value in values.items():
                if value is None and name not in unknown:
                    unknown[name] = _MISSING
            return p.WeatherObserved(**values, unknown_reasons=unknown)

        builder.add(payload, endpoint="weather", at=row["time_utc"], finding="weather")


def _retirement_events(
    builder: _Builder,
    results: list[Any],
    lap_end: dict[tuple[str, int], datetime],
    laps: list[Any],
    session_start: datetime | None,
) -> None:
    lap_ms = {(r["driver_id"], r["lap_number"]): _ms(r["lap_time_s"]) for r in laps}
    for row in results:
        if not (row["dnf"] or row["dns"]):
            continue
        driver = row["driver_id"]
        placed = sorted(n for d, n in lap_end if d == driver)
        if placed:
            last = placed[-1]
            at = lap_end[(driver, last)]
            last_ms = lap_ms.get((driver, last))
            available = at + timedelta(milliseconds=last_ms) if last_ms else at
        elif session_start is not None:
            at = available = session_start
        else:
            builder.out.findings["retirement_not_placed_in_time"] += 1
            continue
        reason = row.get("status_raw")
        builder.add(
            lambda reason=reason: p.CarRetired(
                reason=reason,
                unknown_reasons={} if reason else {"reason": _NOT_PROVIDED},
            ),
            endpoint="session_result",
            at=at,
            available_at=available,
            driver_id=driver,
            quality=_ESTIMATED,
            finding="retirement",
        )


def _unique(out: GeneratedSession) -> GeneratedSession:
    """Keep one event per ID; differing events with one ID are a finding."""
    by_id: dict[Any, list[EventEnvelope]] = defaultdict(list)
    for event in out.events:
        by_id[event.event_id].append(event)
    unique = []
    for versions in by_id.values():
        fingerprints = {v.payload_fingerprint() for v in versions}
        if len(versions) > 1:
            key = "event_id_collision" if len(fingerprints) > 1 else "identical_rows_merged"
            out.findings[key] += len(versions) - 1
        unique.append(min(versions, key=lambda v: v.payload_fingerprint()))
    out.events = sorted(unique, key=lambda e: (e.event_time_utc, str(e.event_id)))
    out.counts = Counter(e.event_type.value for e in out.events)
    return out


# ----------------------------------------------------------------- selection


def _select_sessions(
    connection: Connection, config: EventBuildConfig
) -> tuple[list[str], list[str]]:
    """Return (sessions with OpenF1 timing, selected sessions without it)."""
    s, e = schema.session, schema.event
    query = select(s.c.session_id).join(e, e.c.event_id == s.c.event_id)
    query = query.where(e.c.year.in_(config.seasons))
    if config.event_ids is not None:
        query = query.where(s.c.event_id.in_(sorted(config.event_ids)))
    if config.session_types is not None:
        query = query.where(s.c.session_type.in_(sorted(t.value for t in config.session_types)))
    selected: list[str] = list(connection.execute(query.order_by(s.c.session_id)).scalars())
    timing_tables = (schema.lap, schema.race_control_message, schema.weather_sample)
    has_timing = union_all(
        *(
            select(t.c.session_id).where(t.c.source_provider == PROVIDER.value)
            for t in timing_tables
        )
    ).subquery()
    with_timing: set[str] = set(
        connection.execute(
            select(s.c.session_id).where(
                s.c.session_id.in_(selected),
                exists().where(has_timing.c.session_id == s.c.session_id),
            )
        ).scalars()
    )
    return (
        [sid for sid in selected if sid in with_timing],
        [sid for sid in selected if sid not in with_timing],
    )


# ----------------------------------------------------------------- pipeline


def _issue(rule: str, severity: Severity, detail: str, **key: Any) -> QualityIssue:
    return QualityIssue(
        entity_type="event_log", entity_key=key, rule=rule, severity=severity, detail=detail
    )


_FINDING_SEVERITY = {
    "event_id_collision": Severity.WARNING,
    "lap_not_placed_in_time": Severity.INFO,
    "identical_rows_merged": Severity.INFO,
    "stint_start_estimated": Severity.INFO,
    "stint_lap_corrected": Severity.INFO,
    "stint_superseded": Severity.INFO,
    "pit_entry_unknown": Severity.INFO,
}


def build_events(engine: Engine, config: EventBuildConfig, clock: Clock) -> EventBuildSummary:
    """Generate and store canonical events for the selected sessions.

    Args:
        engine: Database engine (schema current, OpenF1 timing loaded).
        config: Selection and options.
        clock: Clock.

    Returns:
        Run summary.
    """
    params: dict[str, Any] = {"seasons": list(config.seasons), "refresh": config.refresh}
    if config.event_ids:
        params["event_ids"] = sorted(config.event_ids)
    if config.session_types:
        params["session_types"] = sorted(t.value for t in config.session_types)
    with RunRecorder(engine, PIPELINE, params, clock) as recorder:
        with engine.connect() as connection:
            sessions, without = _select_sessions(connection, config)
        recorder.stats["sessions_selected"] = len(sessions) + len(without)
        if not sessions and not without:
            recorder.record_issues(
                [_issue("no_sessions_selected", Severity.WARNING, "no session matches", **params)]
            )
        recorder.record_issues(
            _issue(
                "no_openf1_timing",
                Severity.INFO,
                "no OpenF1 timing stored for this session; events are generated from "
                "OpenF1 timing only (decision H1)",
                session_id=sid,
            )
            for sid in without
        )
        for session_id in sessions:
            _build_session(engine, recorder, session_id, config.refresh, clock)
        stats = dict(recorder.stats)
    return EventBuildSummary(
        run_id=str(recorder.run_id),
        status=recorder.status.value if recorder.status else "unknown",
        stats=stats,
        issues=dict(recorder.issue_counts),
    )


def _build_session(
    engine: Engine, recorder: RunRecorder, session_id: str, refresh: bool, clock: Clock
) -> None:
    with engine.connect() as connection:
        generated = generate_session_events(connection, session_id, clock.now())
    digest = events_sha256(generated.events)
    m = schema.event_log_session
    with engine.begin() as connection:
        existing = (
            connection.execute(select(m).where(m.c.session_id == session_id)).mappings().first()
        )
        if existing is not None:
            same = (
                existing["events_sha256"] == digest
                and existing["generator_version"] == GENERATOR_VERSION
            )
            if same:
                recorder.stats["sessions_unchanged"] += 1
                return
            if not refresh:
                recorder.stats["sessions_outdated"] += 1
                recorder.record_issues(
                    [
                        _issue(
                            "event_log_outdated",
                            Severity.WARNING,
                            f"stored events (generator v{existing['generator_version']}, "
                            f"{existing['event_count']} events) differ from a new generation "
                            f"(v{GENERATOR_VERSION}, {len(generated.events)} events); "
                            "kept; rerun with --refresh to replace them",
                            session_id=session_id,
                        )
                    ]
                )
                return
            recorder.stats["events_replaced"] += delete_session_events(
                connection, session_id, GENERATOR
            )
            connection.execute(m.delete().where(m.c.session_id == session_id))
        rows = [
            event_row(
                event,
                generator=GENERATOR,
                generator_version=GENERATOR_VERSION,
                run_id=recorder.run_id,
            )
            for event in generated.events
        ]
        insert_events(connection, rows)
        times = [e.event_time_utc for e in generated.events]
        connection.execute(
            insert(m).values(
                session_id=session_id,
                generator=GENERATOR,
                generator_version=GENERATOR_VERSION,
                event_count=len(rows),
                events_sha256=digest,
                first_event_utc=min(times) if times else None,
                last_event_utc=max(times) if times else None,
                counts=dict(sorted(generated.counts.items())),
                findings=dict(sorted(generated.findings.items())),
                ingestion_run_id=recorder.run_id,
                generated_at=clock.now(),
            )
        )
    recorder.stats["sessions_generated"] += 1
    recorder.stats["events_written"] += len(rows)
    for name, count in generated.findings.items():
        recorder.stats[f"finding_{name}"] += count
    recorder.record_issues(
        _issue(
            name,
            _FINDING_SEVERITY.get(name, Severity.WARNING),
            f"{count} row(s): {name.replace('_', ' ')}",
            session_id=session_id,
        )
        for name, count in sorted(generated.findings.items())
    )
    logger.info("%s: %d events", session_id, len(rows))


def event_log_lines(engine: Engine, season: int) -> list[dict[str, Any]]:
    """Return the stored event-log manifest of a season, one line per session.

    Args:
        engine: Database engine.
        season: Season.

    Returns:
        Manifest rows with the last replay of each session, if any.
    """
    m, r = schema.event_log_session, schema.replay_run
    ranked = select(
        r.c.session_id,
        r.c.final_state_hash,
        r.c.arrival_order,
        r.c.events_sha256,
        func.row_number()
        .over(partition_by=r.c.session_id, order_by=r.c.finished_at.desc())
        .label("rank"),
    ).subquery()
    latest = select(ranked).where(ranked.c.rank == 1).subquery()
    query = (
        select(
            m,
            latest.c.final_state_hash,
            latest.c.arrival_order,
            latest.c.events_sha256.label("replayed_sha256"),
        )
        .outerjoin(latest, latest.c.session_id == m.c.session_id)
        .where(m.c.session_id.like(f"{season}-%"))
        .order_by(m.c.session_id)
    )
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def format_event_log(season: int, lines: list[dict[str, Any]]) -> str:
    """Format :func:`event_log_lines` as a text table."""
    if not lines:
        return f"no events generated for {season}"
    out = [
        f"event log {season}",
        f"{'session':<14}{'events':>8}  {'laps':>6}{'pits':>6}{'rc':>5}{'wx':>5}  "
        f"{'findings':<44}replay",
    ]
    total = 0
    for line in lines:
        counts, findings = line["counts"], line["findings"]
        total += line["event_count"]
        note = ", ".join(f"{k}={v}" for k, v in findings.items()) or "-"
        if line["final_state_hash"] is None:
            replay = "not replayed"
        elif line["replayed_sha256"] != line["events_sha256"]:
            replay = "replayed older events"
        else:
            replay = f"{line['final_state_hash'][:12]} ({line['arrival_order']})"
        out.append(
            f"{line['session_id']:<14}{line['event_count']:>8}  "
            f"{counts.get('lap_completed', 0):>6}{counts.get('pit_exit', 0):>6}"
            f"{counts.get('race_control_message', 0):>5}{counts.get('weather_observed', 0):>5}  "
            f"{note[:43]:<44}{replay}"
        )
    out.append(f"{len(lines)} sessions, {total} events")
    return "\n".join(out)


def session_events_differ(a: Iterable[EventEnvelope], b: Iterable[EventEnvelope]) -> bool:
    """Whether two event sets differ in content (order and ingestion time ignored)."""
    return events_sha256(a) != events_sha256(b)


__all__ = [
    "GENERATOR",
    "GENERATOR_VERSION",
    "PIPELINE",
    "EventBuildConfig",
    "EventBuildSummary",
    "GeneratedSession",
    "build_events",
    "event_log_lines",
    "format_event_log",
    "generate_session_events",
    "session_events_differ",
]
