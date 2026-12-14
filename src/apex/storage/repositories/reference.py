"""Idempotent writes of reference data.

``upsert_rows`` inserts new rows, updates rows whose values changed (reporting each
change with old and new value) and leaves identical rows untouched, so re-running
an ingestion with unchanged input writes nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, Table, and_, func, insert, select, tuple_, update

from apex.domain.enums import Provider
from apex.storage.schema import source_id_map

_CHUNK = 500


@dataclass(frozen=True)
class ValueChange:
    """One column of one row that changed."""

    table: str
    key: dict[str, Any]
    column: str
    old: Any
    new: Any


@dataclass
class UpsertResult:
    """Counts and changes from an upsert."""

    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    changes: list[ValueChange] = field(default_factory=list)

    def add(self, other: UpsertResult) -> None:
        """Accumulate another result into this one."""
        self.inserted += other.inserted
        self.updated += other.updated
        self.unchanged += other.unchanged
        self.changes.extend(other.changes)


def _key_columns(table: Table) -> list[str]:
    return [column.name for column in table.primary_key.columns]


def _existing(
    connection: Connection, table: Table, keys: list[tuple[Any, ...]], key_cols: list[str]
) -> dict[tuple[Any, ...], dict[str, Any]]:
    found: dict[tuple[Any, ...], dict[str, Any]] = {}
    key_expr = tuple_(*(table.c[name] for name in key_cols))
    for start in range(0, len(keys), _CHUNK):
        chunk = keys[start : start + _CHUNK]
        for row in connection.execute(select(table).where(key_expr.in_(chunk))).mappings():
            found[tuple(row[name] for name in key_cols)] = dict(row)
    return found


def upsert_rows(
    connection: Connection,
    table: Table,
    rows: Sequence[dict[str, Any]],
    *,
    run_id: uuid.UUID,
    provider: Provider,
) -> UpsertResult:
    """Insert or update rows keyed by the table's primary key.

    Args:
        connection: Connection inside the caller's transaction.
        table: Target table (must have provenance columns).
        rows: Column values excluding provenance and timestamps.
        run_id: Ingestion run writing the rows.
        provider: Provider the values came from.

    Returns:
        Counts and per-column changes.

    Raises:
        ValueError: If two input rows share a primary key.
    """
    result = UpsertResult()
    if not rows:
        return result
    key_cols = _key_columns(table)
    keys = [tuple(row[name] for name in key_cols) for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate primary keys in rows for {table.fullname}")
    existing = _existing(connection, table, keys, key_cols)
    provenance = {"source_provider": provider.value, "ingestion_run_id": run_id}
    new_rows: list[dict[str, Any]] = []
    for key, row in zip(keys, rows, strict=True):
        current = existing.get(key)
        if current is None:
            new_rows.append({**row, **provenance})
            continue
        diffs = [name for name in row if name not in key_cols and current[name] != row[name]]
        if not diffs:
            result.unchanged += 1
            continue
        key_dict = dict(zip(key_cols, key, strict=True))
        for name in diffs:
            result.changes.append(
                ValueChange(table.fullname, key_dict, name, current[name], row[name])
            )
        condition = and_(*(table.c[name] == value for name, value in key_dict.items()))
        connection.execute(
            update(table)
            .where(condition)
            .values(**{name: row[name] for name in diffs}, **provenance, updated_at=func.now())
        )
        result.updated += 1
    if new_rows:
        connection.execute(insert(table), new_rows)
        result.inserted += len(new_rows)
    return result


@dataclass(frozen=True)
class IdConflict:
    """A provider ID already mapped to a different APEX ID."""

    entity_type: str
    external_id: str
    existing_apex_id: str
    new_apex_id: str


def register_ids(
    connection: Connection,
    provider: Provider,
    mappings: Iterable[tuple[str, str, str]],
    *,
    run_id: uuid.UUID,
) -> tuple[int, list[IdConflict]]:
    """Record ``(entity_type, external_id, apex_id)`` mappings.

    Existing mappings are never overwritten; a different APEX ID is returned as a
    conflict for the caller to report.

    Returns:
        ``(number inserted, conflicts)``.
    """
    unique = {(entity, external): apex for entity, external, apex in mappings}
    if not unique:
        return 0, []
    key_expr = tuple_(source_id_map.c.entity_type, source_id_map.c.external_id)
    keys = list(unique)
    existing: dict[tuple[str, str], str] = {}
    for start in range(0, len(keys), _CHUNK):
        query = select(
            source_id_map.c.entity_type, source_id_map.c.external_id, source_id_map.c.apex_id
        ).where(
            source_id_map.c.provider == provider.value,
            key_expr.in_(keys[start : start + _CHUNK]),
        )
        for row in connection.execute(query):
            existing[(str(row.entity_type), str(row.external_id))] = str(row.apex_id)
    conflicts = [
        IdConflict(entity, external, existing[(entity, external)], apex)
        for (entity, external), apex in unique.items()
        if (entity, external) in existing and existing[(entity, external)] != apex
    ]
    new = [
        {
            "provider": provider.value,
            "entity_type": entity,
            "external_id": external,
            "apex_id": apex,
            "ingestion_run_id": run_id,
        }
        for (entity, external), apex in unique.items()
        if (entity, external) not in existing
    ]
    if new:
        connection.execute(insert(source_id_map), new)
    return len(new), conflicts
