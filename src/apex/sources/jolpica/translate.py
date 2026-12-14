"""Translate Jolpica records into APEX domain models.

Every adjustment to a source value (slugifying an ID, discarding an invalid code)
is reported as a :class:`QualityIssue` with the original value; nothing is changed
silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time

from apex.core.ids import SLUG_PATTERN, slugify
from apex.domain.enums import EventFormat, SessionLifecycle, SessionType
from apex.domain.identifiers import make_event_id, make_session_id
from apex.domain.quality import QualityIssue, Severity
from apex.domain.reference import Circuit, Driver, Event, Session
from apex.sources.jolpica.schemas import JCircuit, JDriver, JRace, JSessionTime

_TIME = re.compile(r"^(\d{2}):(\d{2}):(\d{2})(?:\.\d+)?Z$")

SESSION_KEY_TYPES: dict[str, SessionType] = {
    "first_practice": SessionType.FP1,
    "second_practice": SessionType.FP2,
    "third_practice": SessionType.FP3,
    "qualifying": SessionType.Q,
    "sprint": SessionType.S,
    "sprint_shootout": SessionType.SQ,
    "sprint_qualifying": SessionType.SQ,
}
"""JRace attribute → session type. Shootout (2023) and Sprint Qualifying (2024+)
both set the sprint grid, so both are ``SQ``."""


@dataclass
class Translation[T]:
    """A translated value plus any issues found."""

    value: T
    issues: list[QualityIssue] = field(default_factory=list)


def parse_utc_time(day: date, text: str | None) -> datetime | None:
    """Combine a date with a Jolpica ``HH:MM:SSZ`` time.

    Args:
        day: Session date.
        text: Time text, or ``None`` when Jolpica omits it.

    Returns:
        Aware UTC datetime, or ``None`` if no time was given.

    Raises:
        ValueError: If the time is not ``HH:MM:SS`` followed by ``Z``.
    """
    if text is None:
        return None
    match = _TIME.fullmatch(text)
    if match is None:
        raise ValueError(f"unrecognised time {text!r}; expected HH:MM:SSZ")
    hour, minute, second = (int(g) for g in match.groups())
    return datetime.combine(day, time(hour, minute, second), tzinfo=UTC)


def to_slug(raw: str, entity_type: str) -> Translation[str]:
    """Use a provider ID as an APEX slug, slugifying it if necessary."""
    if re.fullmatch(SLUG_PATTERN, raw):
        return Translation(raw)
    slug = slugify(raw)
    issue = QualityIssue(
        entity_type=entity_type,
        entity_key={"jolpica_id": raw},
        rule="id_slugified",
        severity=Severity.WARNING,
        detail=f"Jolpica id {raw!r} is not a valid APEX slug; stored as {slug!r}",
    )
    return Translation(slug, [issue])


def infer_format(race: JRace) -> EventFormat:
    """Infer the weekend format from which sessions Jolpica lists."""
    if race.sprint_qualifying is not None:
        return EventFormat.SPRINT_QUALIFYING
    if race.sprint_shootout is not None:
        return EventFormat.SPRINT_SHOOTOUT
    if race.sprint is not None:
        return EventFormat.SPRINT_2021
    return EventFormat.CONVENTIONAL


def listed_sessions(race: JRace) -> dict[SessionType, JSessionTime]:
    """Return the sessions Jolpica lists for a race, including the race itself."""
    sessions: dict[SessionType, JSessionTime] = {
        SessionType.R: JSessionTime(date=race.date, time=race.time)
    }
    for attribute, session_type in SESSION_KEY_TYPES.items():
        value = getattr(race, attribute)
        if value is not None:
            sessions[session_type] = value
    return sessions


def to_circuit(circuit: JCircuit) -> Translation[Circuit]:
    """Translate a circuit. Jolpica does not provide a timezone."""
    slug = to_slug(circuit.circuit_id, "circuit")
    location = circuit.location
    return Translation(
        Circuit(
            circuit_id=slug.value,
            name=circuit.circuit_name,
            locality=location.locality if location else None,
            country=location.country if location else None,
            latitude=location.lat if location else None,
            longitude=location.long if location else None,
            timezone=None,
        ),
        slug.issues,
    )


def to_event(race: JRace, circuit_id: str) -> Translation[Event]:
    """Translate a race weekend into an event."""
    return Translation(
        Event(
            event_id=make_event_id(race.season, race.round),
            year=race.season,
            round=race.round,
            name=race.race_name,
            circuit_id=circuit_id,
            format=infer_format(race),
            race_start_utc=parse_utc_time(race.date, race.time),
        )
    )


def lifecycle_for(
    session_type: SessionType,
    scheduled_date: date,
    start_utc: datetime | None,
    completed: set[SessionType],
    now: datetime,
) -> SessionLifecycle:
    """Decide a session's lifecycle from evidence only.

    Completed needs evidence (results). Otherwise a session is scheduled if it is
    still in the future, and unconfirmed if it is in the past.
    """
    if session_type in completed:
        return SessionLifecycle.COMPLETED
    in_future = start_utc > now if start_utc is not None else scheduled_date > now.date()
    return SessionLifecycle.SCHEDULED if in_future else SessionLifecycle.UNCONFIRMED


def to_sessions(
    race: JRace, completed: set[SessionType], now: datetime
) -> Translation[list[Session]]:
    """Translate the sessions Jolpica lists for a race.

    Args:
        race: Race record.
        completed: Session types with result evidence.
        now: Current time, for scheduled-versus-unconfirmed.

    Returns:
        Sessions plus issues for unparsable times.
    """
    event_id = make_event_id(race.season, race.round)
    sessions: list[Session] = []
    issues: list[QualityIssue] = []
    for session_type, listed in listed_sessions(race).items():
        try:
            start = parse_utc_time(listed.date, listed.time)
        except ValueError as exc:
            start = None
            issues.append(
                QualityIssue(
                    entity_type="session",
                    entity_key={"event_id": event_id, "session_type": session_type.value},
                    rule="unparsable_time",
                    severity=Severity.WARNING,
                    detail=f"{exc}; start time stored as unknown",
                )
            )
        sessions.append(
            Session(
                session_id=make_session_id(event_id, session_type),
                event_id=event_id,
                session_type=session_type,
                lifecycle=lifecycle_for(session_type, listed.date, start, completed, now),
                scheduled_date=listed.date,
                start_utc=start,
            )
        )
    return Translation(sessions, issues)


def to_driver(driver: JDriver) -> Translation[Driver]:
    """Translate a driver, dropping (and reporting) invalid optional values."""
    slug = to_slug(driver.driver_id, "driver")
    issues = list(slug.issues)
    key = {"jolpica_id": driver.driver_id}
    code = driver.code
    if code is not None and not re.fullmatch(r"[A-Z]{3}", code):
        issues.append(
            QualityIssue(
                entity_type="driver",
                entity_key=key,
                rule="invalid_driver_code",
                severity=Severity.WARNING,
                detail=f"code {code!r} is not three capital letters; stored as unknown",
            )
        )
        code = None
    number = driver.permanent_number
    if number is not None and not 1 <= number <= 99:
        issues.append(
            QualityIssue(
                entity_type="driver",
                entity_key=key,
                rule="invalid_permanent_number",
                severity=Severity.WARNING,
                detail=f"permanent number {number} outside 1-99; stored as unknown",
            )
        )
        number = None
    return Translation(
        Driver(
            driver_id=slug.value,
            given_name=driver.given_name,
            family_name=driver.family_name,
            code=code,
            nationality=driver.nationality,
            date_of_birth=driver.date_of_birth,
            permanent_number=number,
        ),
        issues,
    )
