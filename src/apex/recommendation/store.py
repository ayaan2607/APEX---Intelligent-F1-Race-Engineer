"""Stores recommendations and reads them back (decision R6)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert

from apex.core.clock import Clock
from apex.recommendation.record import Recommendation
from apex.storage.schema import recommendation, recommendation_alternative, recommendation_audit


def save(
    engine: Engine,
    run_id: uuid.UUID,
    records: Iterable[Recommendation],
    code_version: str,
    clock: Clock,
) -> int:
    """Insert records of one run; return how many were new.

    A record that is already stored (the replay was moved back over it) is left alone.
    """
    r, a = recommendation, recommendation_alternative
    stored = 0
    with engine.begin() as connection:
        for record in records:
            plain = record.content()
            key = record.recommendation_id(run_id)
            best = record.alternatives[0].points if record.alternatives else None
            names = (
                "session_id",
                "mode",
                "subject",
                "team_id",
                "lap",
                "triggers",
                "status",
                "withheld_reason",
                "action",
                "race_state",
                "benefit",
                "risk",
                "uncertainty",
                "competitors",
                "assumptions",
                "reasons",
                "change_conditions",
                "versions",
                "unknown",
                "state_hash",
                "inputs_sha256",
            )
            found = connection.execute(
                insert(r)
                .values(
                    recommendation_id=key,
                    run_id=run_id,
                    driver_1_id=record.drivers[0],
                    driver_2_id=record.drivers[1] if len(record.drivers) > 1 else None,
                    moment_utc=record.moment_utc,
                    expected_points=None if best is None else float(best),
                    content_sha256=record.content_sha256(),
                    code_version=code_version,
                    created_at=clock.now(),
                    **{name: plain[name] for name in names},
                )
                .on_conflict_do_nothing()
                .returning(r.c.recommendation_id)
            ).first()
            if found is None:
                continue
            stored += 1
            if plain["alternatives"]:
                connection.execute(
                    insert(a), [{"recommendation_id": key, **x} for x in plain["alternatives"]]
                )
    return stored


def latest_run(engine: Engine, session_id: str) -> uuid.UUID | None:
    """The run that stored advice for a session last."""
    r = recommendation
    with engine.connect() as connection:
        return connection.execute(
            select(r.c.run_id)
            .where(r.c.session_id == session_id)
            .order_by(r.c.created_at.desc())
            .limit(1)
        ).scalar()


def load_run(
    engine: Engine,
    run_id: uuid.UUID,
    driver_id: str | None = None,
    laps: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """Stored records of a run in race order, with ``alternatives`` and ``audit``."""
    r, a, u = recommendation, recommendation_alternative, recommendation_audit
    query = select(r).where(r.c.run_id == run_id)
    if driver_id is not None:
        query = query.where((r.c.driver_1_id == driver_id) | (r.c.driver_2_id == driver_id))
    if laps is not None:
        query = query.where(r.c.lap.in_(list(laps)))
    with engine.connect() as connection:
        order = (r.c.moment_utc, r.c.subject, r.c.driver_1_id)
        records = [dict(x) for x in connection.execute(query.order_by(*order)).mappings()]
        mine = {x["recommendation_id"]: x for x in records}
        for record in records:
            record["alternatives"], record["audit"] = [], []
        wanted = list(mine)
        for x in connection.execute(
            select(a).where(a.c.recommendation_id.in_(wanted)).order_by(a.c.rank)
        ).mappings():
            mine[x["recommendation_id"]]["alternatives"].append(dict(x))
        for x in connection.execute(
            select(u).where(u.c.recommendation_id.in_(wanted)).order_by(u.c.created_at, u.c.check)
        ).mappings():
            mine[x["recommendation_id"]]["audit"].append(dict(x))
    return records


__all__ = ["latest_run", "load_run", "save"]
