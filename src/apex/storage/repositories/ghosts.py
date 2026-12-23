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

from sqlalchemy import Engine, insert, select
from sqlalchemy.dialects.postgresql import distinct_on

from apex.storage.schema import ghost_result, ghost_scenario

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
) -> uuid.UUID:
    """Store one calculation of a scenario; return its id."""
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
    """Scenarios, newest first, each with the time of its latest result (None if none)."""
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


def latest_result(engine: Engine, scenario_id: uuid.UUID) -> dict[str, Any] | None:
    """The newest calculation of a scenario, or None."""
    found = results(engine, scenario_id)
    return found[-1] if found else None


__all__ = [
    "STORED",
    "add_result",
    "add_scenario",
    "clean_json",
    "latest_result",
    "results",
    "scenario",
    "scenarios",
    "sha256_of",
]
