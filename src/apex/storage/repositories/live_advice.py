"""Storage of alerts and of the status of advice (``live.alert``, ``live.advice_status``)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import Engine, Table, select
from sqlalchemy.dialects.postgresql import insert

from apex.storage.schema import advice_status, alert, recommendation


class ChangeWriter:
    """Numbers the changes of one run and writes them in the order they happened.

    Args:
        engine: Database.
        run_id: The run, which must be stored already.
    """

    def __init__(self, engine: Engine, run_id: uuid.UUID) -> None:
        """Write for ``run_id``."""
        self._engine, self._run_id = engine, run_id
        self._rows: list[tuple[Table, dict[str, Any]]] = []
        self._seq = {alert.name: 0, advice_status.name: 0}
        self._open: dict[Any, int] = {}

    def add_alert(self, key: Any, raised: bool, values: Mapping[str, Any]) -> None:
        """Keep one change of an alert; ``key`` identifies it while it is open."""
        seq = self._next(alert)
        if raised:
            self._open[key] = seq
        begun = self._open[key] if raised else self._open.pop(key)
        row = {"change": "raised" if raised else "ended", "alert_seq": begun, **values}
        self._rows.append((alert, {"run_id": self._run_id, "seq": seq, **row}))

    def add_status(self, values: Mapping[str, Any]) -> None:
        """Keep one change of status."""
        row = {"run_id": self._run_id, "seq": self._next(advice_status), **values}
        self._rows.append((advice_status, row))

    def _next(self, table: Table) -> int:
        self._seq[table.name] += 1
        return self._seq[table.name]

    def flush(self) -> None:
        """Write what has been kept. It stays kept when that fails."""
        rows = self._rows
        if not rows:
            return
        with self._engine.begin() as connection:
            for table in (alert, advice_status):
                mine = [row for t, row in rows if t is table]
                if mine:
                    # A write whose answer was lost may have been carried out already.
                    connection.execute(insert(table).on_conflict_do_nothing(), mine)
        self._rows = []


def load_alerts(
    engine: Engine,
    run_id: uuid.UUID,
    kinds: Sequence[str] | None = None,
    driver_id: str | None = None,
) -> list[dict[str, Any]]:
    """The alerts of a run in order, each with ``ended_at`` and ``end_reason`` (or ``None``)."""
    query = select(alert).where(alert.c.run_id == run_id).order_by(alert.c.seq)
    with engine.connect() as connection:
        rows = [dict(row) for row in connection.execute(query).mappings()]
    ended = {r["alert_seq"]: r for r in rows if r["change"] == "ended"}
    out = []
    for row in rows:
        if row["change"] != "raised":
            continue
        if kinds is not None and row["kind"] not in kinds:
            continue
        if driver_id is not None and row["driver_id"] not in (None, driver_id):
            continue
        end = ended.get(row["seq"])
        row["ended_at"] = None if end is None else end["at"]
        row["end_reason"] = None if end is None else end["reason"]
        out.append(row)
    return out


def load_statuses(engine: Engine, run_id: uuid.UUID) -> list[dict[str, Any]]:
    """Every status of a run's advice in order, with the action it is about."""
    s, r = advice_status, recommendation
    query = (
        select(s, r.c.lap, r.c.action, r.c.driver_1_id, r.c.driver_2_id)
        .join(r, r.c.recommendation_id == s.c.recommendation_id)
        .where(s.c.run_id == run_id)
        .order_by(s.c.seq)
    )
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


__all__ = ["ChangeWriter", "load_alerts", "load_statuses"]
