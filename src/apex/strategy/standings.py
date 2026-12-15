"""Championship standings before a race, added up from stored results (decision T4).

Race and sprint points of the season's sessions that started before the race. The stored
results are the final ones, so a later disqualification is already in them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, select

from apex.storage.schema import event, session, session_entry, session_result


@dataclass(frozen=True)
class Standing:
    """Points and place before the race."""

    points: float
    place: int


@dataclass(frozen=True)
class Standings:
    """Both championships before a race.

    Attributes:
        drivers: Per driver; only those with a result this season.
        teams: Per team, counting every driver's points for the team he drove for then.
        races: Races counted.
    """

    drivers: dict[str, Standing]
    teams: dict[str, Standing]
    races: int

    def to_dict(self, drivers: tuple[str, ...], team: str) -> dict[str, Any]:
        """What matters for one team: its place, its drivers and the gaps around them."""

        def row(table: dict[str, Standing], name: str) -> dict[str, Any]:
            mine = table.get(name)
            if mine is None:
                return {"points": None, "place": None, "ahead": None, "behind": None}
            others = [s.points for n, s in table.items() if n != name]
            above = [p - mine.points for p in others if p > mine.points]
            below = [mine.points - p for p in others if p <= mine.points]
            return {
                "points": mine.points,
                "place": mine.place,
                "ahead": min(above, default=None),
                "behind": min(below, default=None),
            }

        return {
            "races": self.races,
            "team": row(self.teams, team),
            "drivers": {d: row(self.drivers, d) for d in drivers},
        }


def _ranked(points: dict[str, float]) -> dict[str, Standing]:
    return {
        name: Standing(value, 1 + sum(p > value for p in points.values()))
        for name, value in sorted(points.items(), key=lambda x: (-x[1], x[0]))
    }


def standings_before(engine: Engine, event_id: str) -> Standings:
    """Standings at the start of the event's race (its own sprint included).

    Raises:
        LookupError: when the race or its start time is not stored.
    """
    s, e, r, n = session, event, session_result, session_entry
    with engine.connect() as conn:
        start = conn.execute(
            select(s.c.start_utc).where(s.c.session_id == f"{event_id}-R")
        ).scalar()
        if start is None:
            raise LookupError(f"no start time for {event_id}-R")
        rows = conn.execute(
            select(s.c.session_id, s.c.session_type, r.c.driver_id, n.c.team_id, r.c.points)
            .select_from(r)
            .join(s, s.c.session_id == r.c.session_id)
            .join(e, e.c.event_id == s.c.event_id)
            .join(n, (n.c.session_id == r.c.session_id) & (n.c.driver_id == r.c.driver_id))
            .where(
                e.c.year == int(event_id[:4]),
                s.c.session_type.in_(("R", "S")),
                s.c.start_utc < start,
            )
        ).all()
    drivers: dict[str, float] = {}
    teams: dict[str, float] = {}
    for row in rows:
        points = float(row.points or 0.0)
        drivers[row.driver_id] = drivers.get(row.driver_id, 0.0) + points
        teams[row.team_id] = teams.get(row.team_id, 0.0) + points
    races = {row.session_id for row in rows if row.session_type == "R"}
    return Standings(_ranked(drivers), _ranked(teams), len(races))


__all__ = ["Standing", "Standings", "standings_before"]
