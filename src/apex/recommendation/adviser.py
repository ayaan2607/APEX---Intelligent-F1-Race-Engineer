"""Builds recommendations from a race feed (decisions R1 and R3).

The adviser knows nothing about where the feed comes from: replay and live mode use the
same code. Everything it uses is in the feed at that moment, plus models and settings that
were loaded before the race.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from multiprocessing import get_context, parent_process
from pathlib import Path
from threading import Thread
from typing import Any

import polars as pl
from sqlalchemy import Engine

from apex.core.threads import one_thread_per_library
from apex.domain.enums import EventMode
from apex.domain.events.types import EventType
from apex.features import laps as lap_features
from apex.features.feed import RaceFeed
from apex.intelligence.competitor_runs import (
    PROFILE_VERSION,
    CompetitorContext,
    Rivals,
    competitor_context,
    rivals_at,
)
from apex.models.pace_data import prepare_pace_laps
from apex.racestate import ENGINE_VERSION as STATE_ENGINE_VERSION
from apex.recommendation import explain
from apex.recommendation.record import (
    BUILDER_VERSION,
    CAR,
    ISSUED,
    REQUIRED,
    TEAM,
    WITHHELD,
    Recommendation,
)
from apex.recommendation.triggers import condition
from apex.simulation.runs import ENGINE_VERSION
from apex.simulation.snapshot import RaceSnapshot, snapshot_on_time
from apex.storage.repositories.event_log import events_sha256
from apex.strategy.decision_runs import (
    OPTIMISER_VERSION,
    DecisionContext,
    decide_at,
)
from apex.strategy.optimiser import Plan
from apex.strategy.pit_window import WindowConfig
from apex.strategy.runs import total_laps
from apex.strategy.standings import Standings, standings_before
from apex.strategy.team import TeamConfig
from apex.strategy.team_runs import TEAM_VERSION, decide_team_at, separation_before

WET = ("intermediate", "wet")


class NoAdviceError(Exception):
    """There is no advice at this moment; the message says why."""


@dataclass
class Picture:
    """What is known at one moment, prepared for the decision."""

    snapshot: RaceSnapshot
    table: pl.DataFrame
    pace_laps: pl.DataFrame


def latest_rows(picture: Picture) -> pl.DataFrame:
    """The lap table with a row for every car at the lap of the snapshot.

    A car that has not reached the line keeps its latest row: what was last observed.
    """
    table, target = picture.table, picture.snapshot.lap + 1
    there = set(table.filter(pl.col("lap") == target)["driver_id"].to_list())
    missing = [c.driver_id for c in picture.snapshot.cars if c.driver_id not in there]
    last = (
        table.filter(pl.col("driver_id").is_in(missing) & (pl.col("lap") < target))
        .sort("lap")
        .unique("driver_id", keep="last", maintain_order=True)
        .with_columns(lap=pl.lit(target, dtype=table.schema["lap"]))
    )
    return pl.concat([table, last]).sort("driver_id", "lap")


_HELPER: dict[str, CompetitorContext] = {}


def _end_with_parent() -> None:
    """Leave when the process that started this one has died; nobody else would end it."""
    parent = parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _start_helper(rivals: CompetitorContext) -> None:
    _HELPER["rivals"] = rivals
    Thread(target=_end_with_parent, name="parent", daemon=True).start()


def _rivals_in_helper(*arguments: Any) -> Rivals:
    return rivals_at(_HELPER["rivals"], *arguments)


def nothing_to_check() -> None:
    """A calculation that is never given up."""


KEEP_THROUGH = False
"""Whether a call is also held when the track status has changed since (decision V3)."""


def plans_before(
    previous: Recommendation | None, snapshot: RaceSnapshot, drivers: Collection[str]
) -> dict[str, Plan] | None:
    """The plan advised before for each car (decision V3).

    ``None`` when the situation is a new one: one of the cars has stopped since or is in the pit
    lane, or, without :data:`KEEP_THROUGH`, the track status is another one.
    """
    if previous is None or previous.status != ISSUED or set(previous.drivers) != set(drivers):
        return None
    then_status = condition(previous.race_state["track_status"])
    if not KEEP_THROUGH and then_status != condition(snapshot.track_status):
        return None
    for driver in drivers:
        then, now = previous.race_state["cars"][driver], snapshot.car(driver)
        if now.in_pit or then["in_pit_lane"] or then["stops"] != now.stops:
            return None
    return plans_advised(previous)


def plans_advised(record: Recommendation) -> dict[str, Plan]:
    """The recommended plan of each car of an issued recommendation."""
    best = record.alternatives[0]
    order = [c["driver_id"] for c in best.detail.get("cars", ())] or list(record.drivers)
    return dict(zip(order, best.plan, strict=True))


def _history(previous: Recommendation | None, used: bool, kept: bool) -> dict[str, Any]:
    """What the advice before this one was, for the record."""
    if previous is None or not used:
        return {"previous_advice": None}
    return {
        "previous_advice": {
            "lap": previous.lap,
            "moment_utc": previous.moment_utc.isoformat(),
            "action": previous.action,
            "kept": kept,
        }
    }


@dataclass
class Adviser:
    """The models and settings of one race.

    Attributes:
        total_laps: Race distance.
        separation_s: Shortest time between pit exits of teammates.
        mode: How the race reaches APEX.
        helper: A second process for rival profiles (:meth:`start_helper`).
    """

    decisions: DecisionContext
    rivals: CompetitorContext
    total_laps: int
    separation_s: float
    standings: Standings
    mode: EventMode
    team_config: TeamConfig = field(default_factory=TeamConfig)
    windows: WindowConfig = field(default_factory=WindowConfig)
    helper: ProcessPoolExecutor | None = None

    def picture(self, feed: RaceFeed, driver_id: str, now: datetime) -> Picture:
        """The race as known at ``now``.

        Raises:
            NoAdviceError: when it is not a race state the models cover.
        """
        table = feed.table()
        retired = feed.retired()
        if driver_id in retired:
            raise NoAdviceError(f"{driver_id} has retired")
        latest = table.sort("lap").group_by("driver_id").last()
        latest = latest.filter(~pl.col("driver_id").is_in(sorted(retired)))
        if latest["compound"].is_in(WET).any():
            raise NoAdviceError("cars on wet-weather tyres: dry races only")
        status = feed.track_status()
        if status == "red":
            raise NoAdviceError("red flag: free tyre change not modelled")
        try:
            snapshot = snapshot_on_time(table, driver_id, self.total_laps, now, status, retired)
        except LookupError as error:
            raise NoAdviceError(str(error)) from error
        if snapshot.lap >= self.total_laps - 1:
            raise NoAdviceError("no lap left to stop on")
        return Picture(snapshot, table, prepare_pace_laps(table.lazy()).laps)

    def car(
        self,
        feed: RaceFeed,
        driver_id: str,
        now: datetime,
        triggers: tuple[str, ...],
        previous: Recommendation | None = None,
        check: Callable[[], None] = nothing_to_check,
    ) -> Recommendation:
        """Advice for one car at ``now``.

        Args:
            feed: The race.
            driver_id: The car.
            now: The moment of the decision.
            triggers: Why advice is needed now.
            previous: The advice in force: its plan is kept unless another is clearly better.
            check: Called between simulations; raises :class:`Dropped` to give up.
        """
        picture = None
        try:
            picture = self.picture(feed, driver_id, now)
            snapshot = picture.snapshot
            if snapshot.car(driver_id).in_pit:
                raise NoAdviceError(f"{driver_id} is in the pit lane")
            waiting = self._rivals(feed, picture, driver_id)
            before = plans_before(previous, snapshot, (driver_id,))
            decision = decide_at(
                self.decisions,
                snapshot,
                picture.pace_laps,
                driver_id,
                self.team_config.optimiser,
                previous=None if before is None else before[driver_id],
                check=check,
            )
            rivals = waiting()
        except NoAdviceError as reason:
            return self.withhold(
                feed, CAR, None, (driver_id,), now, triggers, str(reason), picture
            )
        return self._issued(
            feed,
            CAR,
            None,
            (driver_id,),
            now,
            triggers,
            snapshot,
            action=decision.action,
            alternatives=explain.car_alternatives(decision),
            benefit=explain.car_benefit(decision),
            risk=explain.car_risk(decision),
            uncertainty=explain.car_uncertainty(decision),
            competitors=explain.competitors(rivals.profiles, snapshot, driver_id),
            reasons=explain.car_reasons(decision, snapshot, rivals.profiles),
            change_conditions=explain.car_conditions(decision),
            extra={
                "context": list(decision.context),
                "pace_losses": _pace_losses(rivals, (driver_id,)),
                **_history(previous, decision.previous is not None, decision.kept),
            },
        )

    def team(
        self,
        feed: RaceFeed,
        team_id: str,
        drivers: tuple[str, str],
        lead: str,
        now: datetime,
        triggers: tuple[str, ...],
        previous: Recommendation | None = None,
        check: Callable[[], None] = nothing_to_check,
    ) -> Recommendation:
        """Advice for both cars of a team at ``now``.

        ``lead`` is the car that completed its lap first; the race is described from there.
        The other arguments are those of :meth:`car`.
        """
        order = (lead, *(d for d in drivers if d != lead))
        picture = None
        try:
            picture = self.picture(feed, lead, now)
            snapshot = picture.snapshot
            running = {c.driver_id: c for c in snapshot.cars}
            out = [d for d in drivers if d not in running]
            if out:
                raise NoAdviceError(f"{' and '.join(out)} not running: nothing to coordinate")
            if all(running[d].in_pit for d in drivers):
                raise NoAdviceError("both cars are in the pit lane")
            started = {d: self._rivals(feed, picture, d, drivers) for d in drivers}
            before = plans_before(previous, snapshot, drivers)
            decision = decide_team_at(
                self.decisions,
                snapshot,
                picture.pace_laps,
                dict(feed.context.teams),
                team_id,
                self.separation_s,
                self.team_config,
                previous=before,
                check=check,
            )
            rivals: list[dict[str, Any]] = []
            losses: dict[str, int] = {}
            for driver in decision.drivers:
                found = started[driver]()
                rivals.extend(explain.competitors(found.profiles, snapshot, driver))
                losses.update(_pace_losses(found, drivers))
        except NoAdviceError as reason:
            return self.withhold(feed, TEAM, team_id, order, now, triggers, str(reason), picture)
        return self._issued(
            feed,
            TEAM,
            team_id,
            order,
            now,
            triggers,
            snapshot,
            action=explain.team_action(decision),
            alternatives=explain.team_alternatives(decision),
            benefit=explain.team_benefit(decision),
            risk=explain.team_risk(decision),
            uncertainty=explain.team_uncertainty(decision),
            competitors=tuple(rivals),
            reasons=explain.team_reasons(decision, snapshot),
            change_conditions=explain.team_conditions(decision),
            extra={
                "championship": self.standings.to_dict(decision.drivers, team_id),
                "pace_losses": losses,
                **_history(previous, before is not None, decision.kept is not None),
            },
        )

    def _rivals(
        self,
        feed: RaceFeed,
        picture: Picture,
        driver_id: str,
        leave_out: Collection[str] = (),
    ) -> Callable[[], Rivals]:
        """Start the profiles of the rivals that matter to ``driver_id``.

        Returns a function that gives them. With a :attr:`helper` they are computed beside
        the decision; the numbers are the same.
        """
        near = explain.nearest_rivals(picture.snapshot, driver_id, leave_out)
        penalties = [
            e
            for e in feed.engine.history
            if e.event_type in (EventType.PENALTY_ISSUED, EventType.PENALTY_SERVED)
        ]
        arguments = (
            picture.snapshot,
            latest_rows(picture),
            picture.pace_laps,
            penalties,
            driver_id,
            self.windows,
            near,
            True,
        )

        def only_near(found: Rivals) -> Rivals:
            return Rivals([p for p in found.profiles if p.driver_id in near], found.pace_alarms)

        if self.helper is None:
            return lambda: only_near(rivals_at(self.rivals, *arguments))
        job = self.helper.submit(_rivals_in_helper, *arguments)
        return lambda: only_near(job.result())

    def start_helper(self) -> None:
        """Compute rival profiles in a second process from now on."""
        if self.helper is None:
            # A new process, not a copy of this one: copying one with threads can hang on Linux.
            one_thread_per_library()
            spawn = get_context("spawn")
            self.helper = ProcessPoolExecutor(1, spawn, _start_helper, (self.rivals,))

    def close(self) -> None:
        """Stop the second process."""
        if self.helper is not None:
            self.helper.shutdown()
            self.helper = None

    def versions(self, team: bool) -> dict[str, Any]:
        """Versions of every model and engine behind the advice."""
        out: dict[str, Any] = {
            "models": dict(sorted(self.rivals.versions.items())),
            "features": f"{lap_features.FEATURE_SET} v{lap_features.VERSION}",
            "race_state_engine": STATE_ENGINE_VERSION,
            "simulation_engine": ENGINE_VERSION,
            "optimiser": OPTIMISER_VERSION,
            "competitor_profiles": PROFILE_VERSION,
            "record_builder": BUILDER_VERSION,
        }
        return {**out, "team_optimiser": TEAM_VERSION} if team else out

    def assumptions(self, feed: RaceFeed, team: bool) -> dict[str, Any]:
        """What the advice takes for granted."""
        config = self.team_config
        out: dict[str, Any] = {
            "rivals": "stop as the registered stop policy predicts",
            "race_distance_laps": self.total_laps,
            "race_distance_source": "final result when stored, else the circuit's usual distance",
            "calibration_seasons": list(self.decisions.window.seasons),
            "models_may_include_event": True,
            "penalties": "shown, not simulated",
            "red_flags_modelled": False,
            "dry_only": True,
            "fuel_and_engine_modes": "not observable",
            "pit_records": "inferred from tyre changes: a stop is seen one lap late"
            if feed.builder.inferred
            else "observed",
            "optimiser": asdict(replace(config.optimiser, threads=1)),
        }
        out["optimiser"].pop("threads")  # no influence on the result
        if team:
            out["double_stop_s"] = self.separation_s
            out["driver_limit"] = config.driver_limit
            out["driver_weights"] = dict(config.weights)
            out["position_swaps_modelled"] = False
        return out

    def _issued(
        self,
        feed: RaceFeed,
        subject: str,
        team_id: str | None,
        drivers: tuple[str, ...],
        now: datetime,
        triggers: tuple[str, ...],
        snapshot: RaceSnapshot,
        *,
        extra: dict[str, Any],
        **parts: Any,
    ) -> Recommendation:
        unknown = {}
        if not parts["competitors"]:
            unknown["competitors"] = "no other car close enough to matter"
        if parts["benefit"] is None:
            unknown["benefit"] = "every plan compared does the same on the next lap"
        team = subject == TEAM
        return Recommendation(
            session_id=feed.context.session_id,
            mode=self.mode,
            subject=subject,
            team_id=team_id,
            drivers=drivers,
            lap=snapshot.lap,
            moment_utc=now,
            triggers=triggers,
            status=ISSUED,
            withheld_reason=None,
            state_hash=feed.engine.state_hash(),
            inputs_sha256=events_sha256(feed.engine.history),
            race_state={**explain.race_state(snapshot, drivers), **extra},
            assumptions={**self.assumptions(feed, team), "notes": list(snapshot.notes)},
            versions=self.versions(team),
            unknown=unknown,
            **parts,
        )

    def withhold(
        self,
        feed: RaceFeed,
        subject: str,
        team_id: str | None,
        drivers: tuple[str, ...],
        now: datetime,
        triggers: tuple[str, ...],
        reason: str,
        picture: Picture | None = None,
    ) -> Recommendation:
        """A record that says why there is no advice."""
        lap = feed.state.cars[drivers[0]].laps_completed
        state: dict[str, Any] = {
            "lap": lap,
            "total_laps": self.total_laps,
            "track_status": feed.track_status(),
        }
        if picture is not None:
            there = {c.driver_id for c in picture.snapshot.cars}
            state = explain.race_state(picture.snapshot, [d for d in drivers if d in there])
        team = subject == TEAM
        given = ("race_state", "assumptions", "versions", "reasons", "change_conditions")
        return Recommendation(
            session_id=feed.context.session_id,
            mode=self.mode,
            subject=subject,
            team_id=team_id,
            drivers=drivers,
            lap=lap,
            moment_utc=now,
            triggers=triggers,
            status=WITHHELD,
            withheld_reason=reason,
            state_hash=feed.engine.state_hash(),
            inputs_sha256=events_sha256(feed.engine.history),
            race_state=state,
            action=None,
            alternatives=(),
            benefit=None,
            risk=None,
            uncertainty=None,
            competitors=(),
            assumptions=self.assumptions(feed, team),
            reasons=(f"no advice: {reason}",),
            change_conditions=tuple(f"recalculated after {e}" for e in explain.RECALCULATED_ON),
            versions=self.versions(team),
            unknown={n: f"no advice: {reason}" for n in REQUIRED if n not in given},
        )


def _pace_losses(rivals: Rivals, drivers: Collection[str]) -> dict[str, int]:
    """Our cars with a recent unusual pace loss, and its lap. No cause is implied."""
    return {d: lap for d, lap in sorted(rivals.pace_alarms.items()) if d in drivers}


def load_adviser(
    engine: Engine, data_dir: Path, event_id: str, circuit_id: str, mode: EventMode
) -> Adviser:
    """The registered models for one race, calibrated on earlier seasons.

    Raises:
        LookupError: when a needed model is not registered.
    """
    rivals = competitor_context(engine, data_dir, int(event_id[:4]), lambda _: None)
    skip = {"response", "window_calibration", "neutral_rates", "pace", "anomaly"}
    versions = {k: v for k, v in rivals.versions.items() if k not in skip}
    decisions = DecisionContext(rivals.window, rivals.forecaster.policy, versions)
    return Adviser(
        decisions=decisions,
        rivals=rivals,
        total_laps=total_laps(rivals.window, event_id, circuit_id),
        separation_s=separation_before(engine, data_dir, decisions),
        standings=standings_before(engine, event_id),
        mode=mode,
    )


__all__ = ["Adviser", "NoAdviceError", "Picture", "load_adviser", "plans_advised", "plans_before"]
