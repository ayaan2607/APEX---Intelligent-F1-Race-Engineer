"""Ghost scenarios and their results (``strategy.ghost_scenario``, ``strategy.ghost_result``).

Rows are only ever added: the database refuses updates. Revising a scenario stores a new one
that names its parent; recalculating stores another result.
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, insert, select, update
from sqlalchemy.dialects.postgresql import distinct_on

from apex.storage.schema import ghost_follow, ghost_result, ghost_scenario

STORED = (
    "ghost_scenario_id",
    "parent_id",
    "session_id",
    "driver_id",
    "branch_lap",
    "world",
    "plan",
    "interventions",
    "iterations",
    "seed",
    "name",
    "scenario_version",
    "definition_sha256",
    "created_at",
)


def clean_json(value: Any) -> Any:
    """``value`` with non-finite numbers as null, so that it is valid JSON."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): clean_json(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [clean_json(v) for v in value]
    return value


def sha256_of(value: Any) -> str:
    """Fingerprint of a JSON value."""
    text = json.dumps(clean_json(value), sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def add_scenario(engine: Engine, values: dict[str, Any], at: datetime) -> uuid.UUID:
    """Store a scenario; return its id."""
    scenario_id = uuid.uuid4()
    row = {**values, "ghost_scenario_id": scenario_id, "created_at": at}
    with engine.begin() as connection:
        connection.execute(insert(ghost_scenario).values(**row))
    return scenario_id


def add_result(
    engine: Engine,
    scenario_id: uuid.UUID,
    snapshot: dict[str, Any],
    result: dict[str, Any],
    code_version: str,
    seconds: float,
    at: datetime,
    known: tuple[int, datetime] | None = None,
) -> uuid.UUID:
    """Store one calculation of a scenario; return its id.

    ``known`` is, for a ghost that follows a run, the lap and race time it knew.
    """
    result_id = uuid.uuid4()
    snapshot, result = clean_json(snapshot), clean_json(result)
    with engine.begin() as connection:
        connection.execute(
            insert(ghost_result).values(
                ghost_result_id=result_id,
                ghost_scenario_id=scenario_id,
                label=result["label"],
                snapshot=snapshot,
                snapshot_sha256=sha256_of(snapshot),
                result=result,
                model_versions=result["model_versions"],
                engine_version=result["engine_version"],
                ghost_version=result["ghost_version"],
                code_version=code_version,
                seconds=seconds,
                created_at=at,
                known_lap=None if known is None else known[0],
                known_at=None if known is None else known[1],
            )
        )
    return result_id


def scenario(engine: Engine, scenario_id: uuid.UUID) -> dict[str, Any] | None:
    """One scenario, or None."""
    with engine.connect() as connection:
        row = connection.execute(
            select(ghost_scenario).where(ghost_scenario.c.ghost_scenario_id == scenario_id)
        ).first()
    return None if row is None else dict(row._mapping)


def scenarios(
    engine: Engine, session_id: str | None = None, limit: int = 200
) -> list[dict[str, Any]]:
    """Scenarios of stored races, newest first, each with the time of its latest result.

    Ghosts that followed a run are listed with their run (:func:`follows`).
    """
    s, r = ghost_scenario.c, ghost_result.c
    latest = (
        select(r.ghost_scenario_id, r.created_at.label("calculated_at"))
        .ext(distinct_on(r.ghost_scenario_id))
        .order_by(r.ghost_scenario_id, r.created_at.desc())
        .subquery()
    )
    query = (
        select(ghost_scenario, latest.c.calculated_at)
        .outerjoin(latest, latest.c.ghost_scenario_id == s.ghost_scenario_id)
        .where(s.run_id.is_(None))
        .order_by(s.created_at.desc())
        .limit(limit)
    )
    if session_id is not None:
        query = query.where(s.session_id == session_id)
    with engine.connect() as connection:
        return [dict(row._mapping) for row in connection.execute(query)]


def results(engine: Engine, scenario_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every calculation of a scenario, oldest first (results included)."""
    query = (
        select(ghost_result)
        .where(ghost_result.c.ghost_scenario_id == scenario_id)
        .order_by(ghost_result.c.created_at)
    )
    with engine.connect() as connection:
        return [dict(row._mapping) for row in connection.execute(query)]


def ask_follow(
    engine: Engine, run_id: uuid.UUID, driver_id: str, plan: str, name: str, at: datetime
) -> uuid.UUID:
    """Ask a run for a ghost that follows it; the run looks for such rows."""
    follow_id = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(
            insert(ghost_follow).values(
                ghost_follow_id=follow_id,
                run_id=run_id,
                driver_id=driver_id,
                plan=plan,
                name=name,
                asked_at=at,
                status="asked",
                changed_at=at,
            )
        )
    return follow_id


def ask_stop(engine: Engine, run_id: uuid.UUID, follow_id: uuid.UUID) -> bool:
    """Ask a run to end a followed ghost; say whether there was one going on."""
    c = ghost_follow.c
    with engine.begin() as connection:
        done = connection.execute(
            update(ghost_follow)
            .where(c.ghost_follow_id == follow_id, c.run_id == run_id)
            .where(c.status.in_(("asked", "following")))
            .values(stop_asked=True)
        )
    return done.rowcount == 1


def change_follow(engine: Engine, follow_id: uuid.UUID, at: datetime, **values: Any) -> None:
    """Say what became of a followed ghost."""
    with engine.begin() as connection:
        connection.execute(
            update(ghost_follow)
            .where(ghost_follow.c.ghost_follow_id == follow_id)
            .values(changed_at=at, **values)
        )


def follows(engine: Engine, run_id: uuid.UUID, open_only: bool = False) -> list[dict[str, Any]]:
    """The ghosts asked for in a run, oldest first."""
    c = ghost_follow.c
    query = select(ghost_follow).where(c.run_id == run_id).order_by(c.asked_at, c.ghost_follow_id)
    if open_only:
        query = query.where(c.status.in_(("asked", "following")))
    with engine.connect() as connection:
        return [dict(row._mapping) for row in connection.execute(query)]


def latest_result(engine: Engine, scenario_id: uuid.UUID) -> dict[str, Any] | None:
    """The newest calculation of a scenario, or None."""
    found = results(engine, scenario_id)
    return found[-1] if found else None


def latest_known(engine: Engine, scenario_id: uuid.UUID) -> dict[str, Any] | None:
    """The calculation of a followed ghost that knows most of the race, or None."""
    c = ghost_result.c
    query = (
        select(ghost_result)
        .where(c.ghost_scenario_id == scenario_id)
        .order_by(c.known_at.desc(), c.created_at.desc())
        .limit(1)
    )
    with engine.connect() as connection:
        row = connection.execute(query).first()
    return None if row is None else dict(row._mapping)


__all__ = [
    "STORED",
    "add_result",
    "add_scenario",
    "ask_follow",
    "ask_stop",
    "change_follow",
    "clean_json",
    "follows",
    "latest_known",
    "latest_result",
    "results",
    "scenario",
    "scenarios",
    "sha256_of",
]
