"""Tyre stints of stored sessions, with the laps they really covered."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection, select

from apex.domain.enums import SessionType
from apex.domain.stints import spans_of_cars
from apex.storage.schema import event, lap, pit_stop, session, stint

RACES = (SessionType.R.value, SessionType.S.value)


def load_stints(
    connection: Connection, seasons: Sequence[int], session_types: Sequence[str]
) -> list[dict[str, Any]]:
    """Stints of the given seasons, dated like the events (:mod:`apex.domain.stints`).

    In races and sprints ``lap_start`` and ``lap_end`` are corrected where OpenF1 dates the
    stint one lap early; elsewhere they are the source's.

    Returns:
        Rows of ``timing.stint`` with ``event_id`` and ``session_type``, ordered by session,
        driver and stint.
    """

    def rows(table: Any, columns: Sequence[str], types: Sequence[str]) -> list[dict[str, Any]]:
        query = (
            select(session.c.event_id, session.c.session_type, *(table.c[c] for c in columns))
            .join(session, session.c.session_id == table.c.session_id)
            .join(event, event.c.event_id == session.c.event_id)
            .where(
                event.c.year.in_(list(seasons)),
                session.c.session_type.in_(list(types)),
            )
        )
        return [dict(row) for row in connection.execute(query).mappings()]

    key = ("session_id", "driver_id")
    found = rows(
        stint,
        (*key, "stint_number", "compound", "lap_start", "lap_end", "tyre_age_at_start"),
        session_types,
    )
    races = [t for t in session_types if t in RACES]
    spans = spans_of_cars(
        (row for row in found if row["session_type"] in RACES),
        rows(lap, (*key, "lap_number", "is_pit_out_lap"), races),
        rows(pit_stop, (*key, "lap_number"), races),
    )
    for row in found:
        span = spans.get((row["session_id"], row["driver_id"], row["stint_number"]))
        if span is not None:
            row["lap_start"], row["lap_end"] = span.first, span.last
    return sorted(found, key=lambda r: (r["session_id"], r["driver_id"], r["stint_number"]))


__all__ = ["load_stints"]
