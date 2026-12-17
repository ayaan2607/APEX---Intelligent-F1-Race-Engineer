"""Runs with what they look like now (``live.live_run``, ``live.run_board``)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, Select, insert, select, update

from apex.storage.schema import live_run, run_board


def open_board(
    engine: Engine, run_id: uuid.UUID, request: Mapping[str, Any], at: datetime
) -> None:
    """Store how a run was started, before it has a picture."""
    values = {"run_id": run_id, "request": dict(request), "alive_at": at}
    with engine.begin() as connection:
        connection.execute(insert(run_board).values(**values))


def _change(engine: Engine, run_id: uuid.UUID, values: Mapping[str, Any]) -> None:
    with engine.begin() as connection:
        connection.execute(update(run_board).where(run_board.c.run_id == run_id).values(**values))


def keep_alive(engine: Engine, run_id: uuid.UUID, at: datetime) -> None:
    """Give a sign of life."""
    _change(engine, run_id, {"alive_at": at})


def show_board(engine: Engine, run_id: uuid.UUID, board: Mapping[str, Any], at: datetime) -> None:
    """Replace the picture."""
    _change(engine, run_id, {"board": dict(board), "built_at": at, "alive_at": at})


def _runs(with_board: bool) -> Select[Any]:
    b = run_board.c
    more = [b.board] if with_board else []
    return select(live_run, b.request, b.alive_at, b.built_at, *more).outerjoin(
        run_board, b.run_id == live_run.c.run_id
    )


def latest_runs(engine: Engine, limit: int, session_id: str | None = None) -> list[dict[str, Any]]:
    """The latest runs, newest first, each with its request and sign of life."""
    query = _runs(False).order_by(live_run.c.started_at.desc()).limit(limit)
    if session_id is not None:
        query = query.where(live_run.c.session_id == session_id)
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(query).mappings()]


def load_run(engine: Engine, run_id: uuid.UUID, with_board: bool = False) -> dict[str, Any] | None:
    """One run, with its picture if wanted."""
    query = _runs(with_board).where(live_run.c.run_id == run_id)
    with engine.connect() as connection:
        row = connection.execute(query).mappings().first()
    return None if row is None else dict(row)


__all__ = ["keep_alive", "latest_runs", "load_run", "open_board", "show_board"]
