"""One followed ghost, updated from what is known of a race at a moment (decision Q11).

:class:`Follower` turns the lap table of a replay or live run into the steps of
:mod:`apex.ghost.follow` and gives the same kind of result as any other ghost. Nothing later
than the moment is read. Every update starts again from the lap the ghost began on, so that
late or corrected data count; laps whose data have not changed are not simulated again.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from typing import Any

import numpy as np
import polars as pl

from apex.ghost.follow import (
    CannotFollowError,
    GhostCar,
    LapFacts,
    advance,
    facts_of,
    lap_row,
    places,
    run_on,
    snapshot_after,
    start,
)
from apex.ghost.run import GHOST_VERSION, LABEL, effect, finish, timeline
from apex.ghost.scenario import (
    AS_KNOWN_THEN,
    DEFAULT_ITERATIONS,
    Checked,
    Plan,
    check_plan,
    parse_plan,
    plan_text,
)
from apex.ghost.trust import trust_part
from apex.models.pace_data import prepare_pace_laps
from apex.simulation.engine import GREEN, RaceSetup
from apex.simulation.runs import ENGINE_VERSION
from apex.simulation.snapshot import RaceSnapshot, snapshot_on_time
from apex.strategy.decision_runs import DecisionContext, policy_setup
from apex.strategy.optimiser import Optimiser, OptimiserConfig

NOW = "now"
KEEP_PLAN_LAPS = 5
"""Laps for which a best plan found for the Baseline is used again."""
ASSUMPTIONS = (
    "on laps already run, rivals made their real stops: they do not react to the ghost",
    "from now on rivals stop as the stop policy predicts; safety cars, VSCs and retirements"
    " are drawn",
)
NEUTRAL_WARNING = (
    "a safety car or VSC came out while the ghost was followed: the simulator closes the field"
    " up at once, so stops around it are the least certain part"
)


@dataclass(frozen=True)
class Moment:
    """What is known of the race at :attr:`now`."""

    table: pl.DataFrame
    now: datetime
    track_status: str
    retired: frozenset[str] = frozenset()


def plan_from(text: str, lap: int) -> Plan:
    """A plan as typed; ``now:hard`` stops at the end of the lap after ``lap``.

    Raises:
        ValueError: when it cannot be read.
    """
    first, colon, rest = text.strip().partition(":")
    if colon and first.strip().lower() == NOW:
        text = f"{lap + 1}:{rest}"
    return parse_plan(text)


@dataclass
class _Step:
    key: str
    ghost: GhostCar
    row: dict[str, float]


@dataclass
class Follower:
    """A ghost of :attr:`driver_id` in one run.

    Attributes:
        context: The registered models.
        total_laps: Race distance.
        plan_as_typed: Stops asked for.
    """

    context: DecisionContext
    total_laps: int
    driver_id: str
    plan_as_typed: str
    iterations: int = DEFAULT_ITERATIONS
    seed: int = 7
    checked: Checked | None = None
    first_lap: int = 0
    _steps: list[_Step] = field(default_factory=list)
    _own: tuple[int, str, int, Plan] | None = None

    def begin(self, moment: Moment) -> RaceSnapshot:
        """Leave the real car here.

        Raises:
            ValueError: when the plan cannot be driven from here.
            CannotFollowError: when the race state is not covered.
            LookupError: when the car has not completed a lap.
        """
        snapshot = self._now(moment)
        if snapshot.lap >= self.total_laps - 1:
            raise ValueError("no lap left to stop on")
        plan = plan_from(self.plan_as_typed, snapshot.lap)
        self.checked = check_plan(plan, snapshot, self.driver_id)
        self.first_lap = snapshot.lap
        return snapshot

    def _now(self, moment: Moment) -> RaceSnapshot:
        if self.driver_id in moment.retired:
            raise CannotFollowError(f"{self.driver_id} has retired")
        if moment.track_status == "red":
            raise CannotFollowError("red flag: a free tyre change is not modelled")
        running = moment.table.filter(~pl.col("driver_id").is_in(sorted(moment.retired)))
        latest = running.sort("lap").group_by("driver_id").last()
        if latest["compound"].is_in(["intermediate", "wet"]).any():
            raise CannotFollowError("cars on wet-weather tyres: dry races only")
        flag = running.filter(
            (pl.col("driver_id") == self.driver_id) & (pl.col("lap") >= self.total_laps)
        )
        if flag["label_lap_end_utc"].is_not_null().any():
            raise CannotFollowError("the race is over")
        return snapshot_on_time(
            moment.table,
            self.driver_id,
            self.total_laps,
            moment.now,
            moment.track_status,
            moment.retired,
        )

    def update(self, moment: Moment, advised: Plan | None = None) -> dict[str, Any]:
        """The ghost as things stand at ``moment``.

        Args:
            moment: The race.
            advised: The plan advised to the real car, if there is one: the Baseline's.

        Raises:
            CannotFollowError: when the ghost has to end here.
            LookupError: when data are missing; a later moment may do.
        """
        if self.checked is None:
            raise ValueError("the ghost has not begun")
        config = OptimiserConfig(seed=self.seed)
        last = self._now(moment)
        if last.lap < self.first_lap:
            raise LookupError(f"the race is back on lap {last.lap}")
        pace_laps = prepare_pace_laps(moment.table.lazy()).laps
        snapshots = [
            snapshot_after(moment.table, lap, self.total_laps)
            for lap in range(self.first_lap, last.lap)
        ]
        snapshots.append(last)

        def setup_at(snapshot: RaceSnapshot) -> RaceSetup:
            return policy_setup(self.context, snapshot, pace_laps, self.driver_id)

        setups: dict[int, RaceSetup] = {}

        def setup(lap: int) -> RaceSetup:
            if lap not in setups:
                setups[lap] = setup_at(snapshots[lap - self.first_lap])
            return setups[lap]

        neutral_seen = last.track_status != "green"
        ghosts = [start(setup(self.first_lap), self.driver_id, self.checked.plan, self.iterations)]
        rows = [lap_row(ghosts[0], setup(self.first_lap), self.driver_id)]
        key = ""
        for before, after in pairwise(snapshots):
            facts = facts_of(moment.table, after.lap, self.total_laps, after)
            neutral_seen |= facts.status != GREEN
            key = _key(key, before, after, facts, pace_laps)
            n = len(ghosts) - 1
            if n < len(self._steps) and self._steps[n].key == key:
                ghosts.append(self._steps[n].ghost)
                rows.append(self._steps[n].row)
                continue
            del self._steps[n:]
            later = setup(after.lap)
            assert later.state is not None
            times = dict(
                zip((c.driver_id for c in later.cars), later.state.race_time_s, strict=True)
            )
            ghost = advance(ghosts[-1], setup(before.lap), self.driver_id, facts, times, config)
            rows.append(lap_row(ghost, later, self.driver_id))
            self._steps.append(_Step(key, ghost, rows[-1]))
            ghosts.append(ghost)
        baseline, source = self._baseline(setup(last.lap), last, advised, config)
        return self._result(
            ghosts[-1],
            rows,
            last,
            setup(last.lap),
            moment,
            (baseline, source),
            neutral_seen,
            config,
        )

    def _baseline(
        self,
        setup: RaceSetup,
        snapshot: RaceSnapshot,
        advised: Plan | None,
        config: OptimiserConfig,
    ) -> tuple[Plan, str]:
        """What the real car is taken to do from now on, and where that comes from."""
        car = snapshot.car(self.driver_id)
        if advised is not None and not car.in_pit and all(s[0] > snapshot.lap for s in advised):
            return advised, "the plan advised to the car"
        if snapshot.lap >= self.total_laps - 2:
            return (), "no stop: the race is almost over"
        if self._own is not None:
            lap, status, stops, plan = self._own
            fresh = 0 <= snapshot.lap - lap < KEEP_PLAN_LAPS
            same = status == snapshot.track_status and stops == car.stops
            if fresh and same and all(s[0] > snapshot.lap for s in plan):
                return plan, f"the best plan found after lap {lap}"
        optimiser = Optimiser(setup, self.driver_id, config)
        best = optimiser.decide(car.compound_rule_met, sensitivity=False).chosen.plan
        self._own = (snapshot.lap, snapshot.track_status, car.stops, best)
        return best, f"the best plan found after lap {snapshot.lap}"

    def _result(
        self,
        ghost: GhostCar,
        rows: list[dict[str, float]],
        last: RaceSnapshot,
        setup: RaceSetup,
        moment: Moment,
        baseline: tuple[Plan, str],
        neutral_seen: bool,
        config: OptimiserConfig,
    ) -> dict[str, Any]:
        assert self.checked is not None
        plan, source = baseline
        lap = last.lap
        optimiser = Optimiser(setup, self.driver_id, config)
        k = optimiser.k
        base_run = optimiser.run(plan, self.iterations, trace=True)
        ghost_run = run_on(ghost, setup, self.driver_id, config)
        here = round(float(np.median(places(ghost, setup, self.driver_id))))
        warnings = list(self.checked.warnings)
        if neutral_seen:
            warnings.append(NEUTRAL_WARNING)
        for planned, made in ghost.moved:
            warnings.append(
                f"the stop planned for lap {planned} was made on lap {made}, when the safety car"
                " or VSC came out, as the forecast assumes"
            )
        return {
            "label": LABEL,
            "ghost_version": GHOST_VERSION,
            "engine_version": ENGINE_VERSION,
            "model_versions": dict(self.context.versions),
            "lap": lap,
            "iterations": self.iterations,
            "seed": self.seed,
            "timelines": {
                "baseline": {
                    "plan": plan_text(plan),
                    "timeline": timeline(base_run, k, lap, setup.laps),
                    "finish": finish(base_run, k, last.car(self.driver_id).position),
                },
                "ghost": {
                    "plan": plan_text(ghost.plan),
                    "timeline": timeline(ghost_run, k, lap, setup.laps),
                    "finish": finish(ghost_run, k, here),
                },
            },
            "effect": effect(base_run, ghost_run, k, lap),
            "follow": {
                "first_lap": self.first_lap,
                "asked_plan": plan_text(self.checked.plan),
                "known_lap": lap,
                "known_at": moment.now.isoformat(),
                "stops_made": plan_text(ghost.made),
                "baseline_from": source,
                "past": rows,
            },
            "warnings": warnings,
            "assumptions": [*self.checked.assumptions, *ASSUMPTIONS],
            "trust": trust_part(AS_KNOWN_THEN, lap, setup.laps, None),
        }


def _key(
    before_that: str,
    before: RaceSnapshot,
    after: RaceSnapshot,
    facts: LapFacts,
    pace_laps: pl.DataFrame,
) -> str:
    """Fingerprint of everything one step uses, and of the steps before it."""
    pace = pace_laps.filter(pl.col("lap") <= after.lap).hash_rows(seed=0).sort()
    text = f"{before_that}|{before}|{after}|{facts}|{pace.to_list()}"
    return hashlib.sha256(text.encode()).hexdigest()


__all__ = ["NOW", "Follower", "Moment", "plan_from"]
