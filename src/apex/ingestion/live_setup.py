"""What live mode must know before the first message: the session and its drivers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine, select

from apex.domain.enums import SessionType
from apex.features.laps import SessionContext
from apex.ingestion.common import validate_records
from apex.ingestion.historical_events import car_numbers
from apex.ingestion.openf1_timing import (
    load_schedule,
    match_sessions,
    reference_view,
    resolve_drivers,
)
from apex.sources.openf1.client import LIVE_MARGIN, OpenF1Client
from apex.sources.openf1.schemas import ODriver, OSession
from apex.storage import schema


class NotLiveError(RuntimeError):
    """OpenF1 does not treat the session as live now."""


@dataclass(frozen=True)
class LiveTarget:
    """A session to follow.

    Attributes:
        session_key: OpenF1's key.
        context: Static facts, with the team of every driver.
        numbers: Race number -> driver.
        start, end: Scheduled start and end.
        notes: Entries that could not be matched to a driver or team.
    """

    session_key: int
    context: SessionContext
    numbers: Mapping[int, str]
    start: datetime | None
    end: datetime | None
    notes: tuple[str, ...] = ()


def _circuit(engine: Engine, event_id: str) -> str:
    event = schema.event
    with engine.connect() as connection:
        found = connection.execute(
            select(event.c.circuit_id).where(event.c.event_id == event_id)
        ).scalar()
    if found is None:
        raise LookupError(f"{event_id} is not in the schedule; run `apex ingest jolpica` first")
    return str(found)


def stored_target(engine: Engine, context: SessionContext, session_key: int) -> LiveTarget:
    """The facts of a session that is already stored, for a simulated feed."""
    session = schema.session
    with engine.connect() as connection:
        numbers = car_numbers(connection, context.session_id)
        start = connection.execute(
            select(session.c.start_utc).where(session.c.session_id == context.session_id)
        ).scalar()
    return LiveTarget(session_key, context, numbers, start, None)


def live_target(
    engine: Engine, client: OpenF1Client, event_id: str, session_type: SessionType, now: datetime
) -> LiveTarget:
    """Find the session at OpenF1 and match its entries.

    Raises:
        LookupError: when the session is unknown to APEX or OpenF1.
        NotLiveError: when it is not live now. Old data must never pass as live.
    """
    year = int(event_id[:4])
    circuit = _circuit(engine, event_id)
    records = client.records("sessions", year=year).items
    osessions, _ = validate_records(OSession, records, "session", ("session_key",))
    matches, _ = match_sessions(osessions, load_schedule(engine, year))
    wanted = f"{event_id}-{session_type.value}"
    found = [o for o in osessions if (m := matches.get(o.session_key)) and m.session_id == wanted]
    if not found:
        raise LookupError(f"OpenF1 does not list {wanted}")
    osession = found[0]
    end = osession.date_end or osession.date_start + timedelta(hours=3)
    if not osession.date_start - LIVE_MARGIN <= now <= end + LIVE_MARGIN:
        raise NotLiveError(
            f"{wanted} is not live now: OpenF1 gives {osession.date_start:%Y-%m-%d %H:%M} to"
            f" {end:%H:%M} UTC. Use `apex replay run` or `apex live simulate` for past races"
        )
    session = matches[osession.session_key]
    entries = client.records("drivers", session_key=osession.session_key).items
    odrivers, _ = validate_records(ODriver, entries, "driver", ("driver_number",))
    with engine.connect() as connection:
        reference = reference_view(connection, session)
    resolved = resolve_drivers(session, odrivers, reference)
    teams = {driver: team for driver, team in reference.session_entries.values()}
    teams.update({str(e["driver_id"]): str(e["team_id"]) for e in resolved.new_entries})
    teams = {d: t for d, t in teams.items() if d in resolved.drivers.values()}
    if not teams:
        raise LookupError(f"no entry of {wanted} could be matched to a driver")
    return LiveTarget(
        session_key=osession.session_key,
        context=SessionContext(wanted, year, circuit, session_type.value, teams),
        numbers=resolved.drivers,
        start=osession.date_start,
        end=end,
        notes=tuple(issue.detail for issue in resolved.issues),
    )


__all__ = ["LiveTarget", "NotLiveError", "live_target", "stored_target"]
