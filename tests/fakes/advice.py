"""An adviser that answers at once with a given plan and remembers what it was asked."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from apex.domain.enums import EventMode
from apex.features.feed import RaceFeed
from apex.recommendation.record import Alternative, Recommendation
from apex.strategy.optimiser import Plan, action_of

STAY: Plan = ()


def stay_out(_: int) -> Plan:
    """No further stop."""
    return STAY


def advice(
    lap: int,
    now: datetime,
    plans: tuple[Plan, ...] = (STAY,),
    drivers: tuple[str, ...] = ("ada_testa",),
    **changes: Any,
) -> Recommendation:
    """A complete record with the given plans."""
    team = len(drivers) == 2
    cars = {d: {"stops": 0, "in_pit_lane": False} for d in drivers}
    action = "; ".join(action_of(p, lap) for p in plans)
    detail = {"cars": [{"driver_id": d} for d in drivers]} if team else {}
    values: dict[str, Any] = {
        "session_id": "2024-01-R",
        "mode": EventMode.SIMULATED,
        "subject": "team" if team else "car",
        "team_id": "team_x" if team else None,
        "drivers": drivers,
        "lap": lap,
        "moment_utc": now,
        "triggers": ("lap completed",),
        "status": "issued",
        "withheld_reason": None,
        "state_hash": "",
        "inputs_sha256": "",
        "race_state": {"track_status": "green", "cars": cars, "pace_losses": {}},
        "action": action,
        "alternatives": (Alternative(1, action, plans, 10.0, 4.0, 0.0, 0.0, detail),),
        "benefit": {"points": 0.1},
        "risk": {"p_lose_places": 0.1},
        "uncertainty": {"ties": 0},
        "competitors": (),
        "assumptions": {"dry_only": True},
        "reasons": ("because",),
        "change_conditions": ("a safety car",),
        "versions": {"optimiser": 2},
        "unknown": {"competitors": "nobody near"},
    }
    return Recommendation(**{**values, **changes})


@dataclass
class FakeAdviser:
    """Gives ``plan(lap)`` for every car.

    Attributes:
        asked: ``(now, triggers, previous action)`` of every question.
        during: Called while it "calculates".
    """

    total_laps: int = 10
    plan: Callable[[int], Plan] = stay_out
    changes: dict[str, Any] = field(default_factory=dict)
    during: Callable[[Callable[[], None]], None] = lambda check: check()
    asked: list[tuple[datetime, tuple[str, ...], str | None]] = field(default_factory=list)

    def _answer(
        self,
        feed: RaceFeed,
        drivers: tuple[str, ...],
        now: datetime,
        triggers: tuple[str, ...],
        previous: Recommendation | None,
        check: Callable[[], None],
    ) -> Recommendation:
        self.asked.append((now, triggers, previous.action if previous is not None else None))
        self.during(check)
        lap = feed.state.cars[drivers[0]].laps_completed
        return advice(
            lap,
            now,
            (self.plan(lap),) * len(drivers),
            drivers,
            triggers=triggers,
            state_hash=feed.engine.state_hash(),
            inputs_sha256=str(feed.table().height),
            **self.changes,
        )

    def car(
        self,
        feed: RaceFeed,
        driver: str,
        now: datetime,
        triggers: tuple[str, ...],
        previous: Recommendation | None,
        check: Callable[[], None],
    ) -> Recommendation:
        """Advice for one car."""
        return self._answer(feed, (driver,), now, triggers, previous, check)

    def team(
        self,
        feed: RaceFeed,
        team: str,
        drivers: tuple[str, str],
        lead: str,
        now: datetime,
        triggers: tuple[str, ...],
        previous: Recommendation | None,
        check: Callable[[], None],
    ) -> Recommendation:
        """Advice for two cars."""
        order = (lead, next(d for d in drivers if d != lead))
        return self._answer(feed, order, now, triggers, previous, check)

    def withhold(
        self,
        feed: RaceFeed,
        subject: str,
        team: str | None,
        cars: tuple[str, ...],
        now: datetime,
        triggers: tuple[str, ...],
        reason: str,
    ) -> Recommendation:
        """No advice."""
        lap = feed.state.cars[cars[0]].laps_completed
        return advice(
            lap,
            now,
            ((),) * len(cars),
            cars,
            triggers=triggers,
            status="withheld",
            withheld_reason=reason,
            action=None,
            alternatives=(),
            unknown={n: reason for n in ("competitors", "action", "alternatives")},
        )
