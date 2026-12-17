"""What the API reads from the database."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, func, select

from apex.storage import schema
from apex.storage.repositories.live_advice import load_statuses

_SHORT = (
    "recommendation_id",
    "subject",
    "team_id",
    "lap",
    "moment_utc",
    "triggers",
    "status",
    "withheld_reason",
    "action",
    "expected_points",
    "reasons",
)


def stored_races(engine: Engine, season: int | None = None) -> list[dict[str, Any]]:
    """Races whose events are stored, newest first."""
    e, s, log, circuit = schema.event, schema.session, schema.event_log_session, schema.circuit
    query = (
        select(
            e.c.event_id,
            e.c.year.label("season"),
            e.c.round,
            e.c.name,
            circuit.c.name.label("circuit"),
            s.c.session_id,
            log.c.first_event_utc.label("first_utc"),
            log.c.last_event_utc.label("last_utc"),
        )
        .join(s, s.c.event_id == e.c.event_id)
        .join(log, log.c.session_id == s.c.session_id)
        .join(circuit, circuit.c.circuit_id == e.c.circuit_id)
        .where(s.c.session_type == "R")
        .order_by(e.c.event_id.desc())
    )
    if season is not None:
        query = query.where(e.c.year == season)
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def entries(engine: Engine, session_id: str) -> list[dict[str, Any]]:
    """Who entered a session."""
    x, d, t = schema.session_entry, schema.driver, schema.team
    query = (
        select(
            x.c.driver_id,
            d.c.code,
            func.concat(d.c.given_name, " ", d.c.family_name).label("name"),
            x.c.team_id,
            t.c.name.label("team"),
            x.c.car_number,
        )
        .join(d, d.c.driver_id == x.c.driver_id)
        .join(t, t.c.team_id == x.c.team_id)
        .where(x.c.session_id == session_id)
        .order_by(t.c.name, x.c.car_number)
    )
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def advice_of_run(
    engine: Engine, run: dict[str, Any], driver_id: str | None, laps: Sequence[int] | None
) -> list[dict[str, Any]]:
    """The recommendations of a run in race order, in short, each with its history."""
    r = schema.recommendation
    query = (
        select(*(r.c[name] for name in _SHORT), r.c.driver_1_id, r.c.driver_2_id)
        .where(r.c.session_id == run["session_id"], r.c.run_id == run["run_id"])
        .order_by(r.c.moment_utc)
    )
    if driver_id is not None:
        query = query.where((r.c.driver_1_id == driver_id) | (r.c.driver_2_id == driver_id))
    if laps is not None:
        query = query.where(r.c.lap.in_(list(laps)))
    with engine.connect() as connection:
        rows = [dict(row) for row in connection.execute(query).mappings()]
    history: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for status in load_statuses(engine, run["run_id"]):
        kept = {n: status[n] for n in ("status", "at", "reason", "valid_until", "act_by")}
        history.setdefault(status["recommendation_id"], []).append(kept)
    for row in rows:
        row["drivers"] = [d for d in (row.pop("driver_1_id"), row.pop("driver_2_id")) if d]
        row["history"] = history.get(row["recommendation_id"], [])
    return rows


def one_advice(engine: Engine, recommendation_id: uuid.UUID) -> dict[str, Any] | None:
    """One recommendation in full."""
    r, a = schema.recommendation, schema.recommendation_alternative
    with engine.connect() as connection:
        row = (
            connection.execute(select(r).where(r.c.recommendation_id == recommendation_id))
            .mappings()
            .first()
        )
        if row is None:
            return None
        options = connection.execute(
            select(a).where(a.c.recommendation_id == recommendation_id).order_by(a.c.rank)
        ).mappings()
        out = {**row, "alternatives": [dict(x) for x in options]}
    out["drivers"] = [d for d in (out.pop("driver_1_id"), out.pop("driver_2_id")) if d]
    return out


def last_moment(records: Sequence[dict[str, Any]], name: str) -> datetime | None:
    """The latest time under ``name``."""
    found = [r[name] for r in records if r[name] is not None]
    return max(found, default=None)


__all__ = ["advice_of_run", "entries", "last_moment", "one_advice", "stored_races"]
