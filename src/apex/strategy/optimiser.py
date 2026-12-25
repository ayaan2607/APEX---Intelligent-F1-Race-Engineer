"""M05 context-aware pit decisions for one car (decisions X2-X4).

At the end of a lap the optimiser asks: stop now (on which tyre), or stay out until
which lap? It compares whole plans for the rest of the race but only the next
decision is meant to be carried out; it is evaluated again when the race changes.

1. **Candidates** (:func:`candidate_plans`): up to two more stops, over a grid of
   laps and the three dry compounds, that satisfy the two-compound rule and keep
   every stint within :attr:`OptimiserConfig.stint_limits` (default :data:`MAX_STINT`).
2. **Pre-selection** by a closed-form time (tyre wear plus stop losses), keeping the
   best plan for each next stop lap and compound. Traffic is ignored here.
3. **Successive halving**: the survivors are simulated to the flag with common random
   numbers, more iterations for fewer plans. Rivals follow the stop policy, so they
   react to safety cars and to undercuts. The focus car brings a planned stop
   forward when a safety car or VSC comes out near it.
4. **Objective**: expected championship points minus a small weight per position (so
   places outside the points still count), optionally averaged with the mean of the
   worst outcomes (CVaR) for a risk-averse choice.

   With :attr:`OptimiserConfig.cheap_stops` every plan may also add a stop under a new safety
   car or VSC, not only bring a planned one forward (Milestone 38).

5. **Steadiness** (decision V3): the plan advised before, if it can still be driven, is
   simulated along with the finalists. Its *call*, what to do on the next lap, is kept unless a
   plan with another call is clearly better. Later stops are always the best ones.

Options whose difference is within simulation noise are reported as ties. Every
number is a prediction of a model, not an observed outcome. Dry, uninterrupted
racing only: red flags (a free change of tyres) are not modelled.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from apex.models.race_data import RACE_POINTS
from apex.simulation.engine import (
    GREEN,
    NeutralRule,
    RaceSetup,
    SimulationResult,
    Stint,
    simulate,
)
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.pit_window import NEVER

COMPOUNDS = ("soft", "medium", "hard")
MAX_STINT = {"soft": 20, "medium": 42, "hard": 55}
"""Longest stint considered. The tyre curve has no cliff, so longer stints would look
better than anyone has shown them to be. Medium and hard: about the longest usual
stints of 2023-2024. Soft: shorter than the longest seen, because the curve flatters
long soft stints; chosen from 12, 20 and 30 laps on 2023-2024 (decision X3)."""
Limits = tuple[int, int, int]
"""Longest stint per compound, in the order of :data:`COMPOUNDS`."""
PRESENT_LIMITS: Limits = (MAX_STINT["soft"], MAX_STINT["medium"], MAX_STINT["hard"])
MIN_STINT = 5
FIRST_OFFSETS = (1, 2, 3, 4, 6, 8, 10, 13, 16, 20, 25, 30, 36, 42, 50)
SECOND_STEP = 4
PLAN_LENGTH = 4
"""Common length of the focus car's strategy, so that every plan shares its draws."""
Plan = tuple[tuple[int, str], ...]
CHEAP_STOPS: tuple[str, ...] = ()
"""What new configurations use (:attr:`OptimiserConfig.cheap_stops`), decision X11."""
LAPS_AFTER_CHEAP_STOP = 3
"""No cheap stop this close to the flag."""


@dataclass(frozen=True)
class OptimiserConfig:
    """Settings of one decision.

    Attributes:
        stages: ``(plans kept, iterations)`` per simulation round.
        position_weight: Points one finishing position is worth outside the points.
        risk_weight: 0 maximises the mean; 1 maximises the mean of the worst
            :attr:`risk_share` of outcomes.
        reaction_laps: A planned stop this close is brought forward under a new
            safety car or VSC.
        stint_limits: Longest stint considered on soft, medium and hard tyres.
        sensitivity_iterations: Simulations per plan and changed assumption.
        sensitivity_options: How many of the best plans each changed assumption compares.
        threads: Simulations run side by side (the results do not depend on it). More than two
            hold each other up: on Linux four take almost twice as long.
        tie_z: Differences below this many standard errors are ties.
        keep_margin: Objective points a plan must gain to change the call advised before.
        keep_z: The gain must also exceed this many of its standard errors.
        extra_stop_z: A plan is chosen over the best one with fewer stops only when its gain
            exceeds this many standard errors. ``None``: the higher score wins (Milestone 36).
        cheap_stops: Tyres one of which every plan may fit in one stop more under a new safety
            car or VSC, if that is worth more. Empty: no such stop (Milestone 38).
        cheap_iterations: Simulations per plan and tyre to choose it.
    """

    stages: tuple[tuple[int, int], ...] = ((16, 100), (6, 400), (4, 2000))
    position_weight: float = 0.05
    risk_weight: float = 0.0
    risk_share: float = 0.2
    reaction_laps: int = 10
    tie_z: float = 2.0
    keep_margin: float = 0.05
    keep_z: float = 2.0
    extra_stop_z: float | None = 2.0
    cheap_stops: tuple[str, ...] = CHEAP_STOPS
    cheap_iterations: int = 400
    seed: int = 7
    sensitivity_iterations: int = 300
    sensitivity_options: int = 3
    threads: int = 2
    stint_limits: Limits = PRESENT_LIMITS


@dataclass(frozen=True)
class PlanOption:
    """One plan and its simulated result.

    Attributes:
        plan: Planned stops as ``(lap, compound)``; empty = no further stop.
        score: The objective.
        points: Expected championship points.
        position: Expected finishing position.
        p10: Good-case position (10 % quantile).
        p90: Bad-case position (90 % quantile).
        worst_points: Mean points over the worst ``risk_share`` of outcomes.
        p_lose: P(finishing behind the current position).
        p_gain: P(finishing ahead of the current position).
        position_after_stop: Expected position one lap after the next stop (None
            without one): what is given up for the moment.
        gap_to_best: Score difference to the chosen plan: 0 for that one, else negative,
            or slightly positive when the plan advised before was kept.
        gap_se: Standard error of that difference.
        tie: The difference is within noise.
        iterations: Simulations behind the numbers.
        tyre_s: Tyre time of the plan to the flag (closed form), seconds.
        pit_s: Expected stop losses of the plan, seconds.
        cheap_stop: Tyre of the stop the plan adds under a new safety car or VSC, if any.
    """

    plan: tuple[tuple[int, str], ...]
    score: float
    points: float
    position: float
    p10: float
    p90: float
    worst_points: float
    p_lose: float
    p_gain: float
    position_after_stop: float | None
    gap_to_best: float
    gap_se: float
    tie: bool
    iterations: int
    tyre_s: float
    pit_s: float
    cheap_stop: str | None = None


@dataclass(frozen=True)
class SensitivityCase:
    """The finalists under one changed assumption."""

    name: str
    best: tuple[tuple[int, str], ...]
    regret: float
    flips: bool


@dataclass(frozen=True)
class Decision:
    """The recommendation at the end of :attr:`lap` (see the module docstring)."""

    driver_id: str
    lap: int
    position: int
    action: str
    chosen: PlanOption
    options: tuple[PlanOption, ...]
    context: tuple[str, ...]
    sensitivity: tuple[SensitivityCase, ...] = ()
    candidates: int = 0
    notes: tuple[str, ...] = field(default=())
    previous: Plan | None = None
    """The plan advised before, as far as it could still be driven."""

    @property
    def kept(self) -> bool:
        """The call advised before was kept although a plan with another one scored higher."""
        if self.previous is None:
            return False
        call = call_of(self.chosen.plan, self.lap)
        return call == call_of(self.previous, self.lap) and any(
            o.gap_to_best > 0 and call_of(o.plan, self.lap) != call for o in self.options
        )

    @property
    def cautious(self) -> PlanOption | None:
        """The higher-scoring plan with more stops passed over as not clearly better."""
        more = [
            o
            for o in self.options
            if o.gap_to_best > 0 and len(o.plan) > len(self.chosen.plan) and not self.kept
        ]
        return max(more, key=lambda o: o.gap_to_best, default=None)

    @property
    def ties(self) -> tuple[PlanOption, ...]:
        """Options as good as the chosen one within noise."""
        return tuple(o for o in self.options if o.tie and o.plan != self.chosen.plan)


def action_of(plan: Sequence[tuple[int, str]], lap: int) -> str:
    """The next decision a plan stands for, in words."""
    if not plan:
        return "stay out to the flag"
    first, compound = plan[0]
    if first == lap + 1:
        return f"pit now for {compound}"
    return f"stay out, pit on lap {first} for {compound}"


def candidate_plans(
    lap: int,
    total_laps: int,
    compound: str,
    tyre_age: float,
    rule_met: bool,
    limits: Limits = PRESENT_LIMITS,
) -> list[tuple[tuple[int, str], ...]]:
    """Every feasible plan on the grid (see the module docstring)."""
    last = total_laps - 1
    longest = dict(zip(COMPOUNDS, limits, strict=True))
    plans: list[tuple[tuple[int, str], ...]] = []

    def lasts(tyre: str, laps: float) -> bool:
        return laps <= longest[tyre]

    left = total_laps - lap
    if rule_met and lasts(compound, tyre_age + left):
        plans.append(())
    first_laps = [lap + k for k in FIRST_OFFSETS if lap + k <= last]
    # An old tyre may already be past the limit: then the next laps stay possible.
    reach = max(longest[compound], tyre_age + 3)
    for first in first_laps:
        if tyre_age + (first - lap) > reach:
            continue
        for a in COMPOUNDS:
            met = rule_met or a != compound
            if met and lasts(a, total_laps - first):
                plans.append(((first, a),))
            for second in range(first + MIN_STINT, total_laps - MIN_STINT + 1, SECOND_STEP):
                if not lasts(a, second - first):
                    break
                for b in COMPOUNDS:
                    if (met or b != compound) and lasts(b, total_laps - second):
                        plans.append(((first, a), (second, b)))
    if not plans:
        # Nothing fits (a late rule stop on worn tyres): stop as soon as possible.
        plans = [((lap + 1, a),) for a in COMPOUNDS if rule_met or a != compound]
    return plans


def carried(
    plan: Plan,
    lap: int,
    total_laps: int,
    compound: str,
    tyre_age: float,
    rule_met: bool,
    limits: Limits = PRESENT_LIMITS,
) -> Plan | None:
    """An earlier plan as it can still be driven after ``lap`` by a car that did not stop.

    A stop that is overdue is made at once. ``None`` when the plan breaks a rule of
    :func:`candidate_plans` by now.
    """
    longest = dict(zip(COMPOUNDS, limits, strict=True))
    stops: list[tuple[int, str]] = []
    for stop, tyre in plan:
        stops.append((max(stop, lap + 1, stops[-1][0] + MIN_STINT if stops else 0), tyre))
    if stops and stops[-1][0] >= total_laps:
        return None
    start, age, fitted = lap, tyre_age, compound
    met = rule_met
    for stop, tyre in [*stops, (total_laps, "")]:
        length = stop - start
        # An old tyre may already be past the limit: the next laps stay possible.
        soon = start == lap and length <= 3 and bool(tyre)
        if age + length > longest[fitted] and not soon:
            return None
        met = met or (bool(tyre) and tyre != fitted)
        start, age, fitted = stop, 0.0, tyre
    return tuple(stops) if met else None


def stops_next(plan: Plan, lap: int) -> bool:
    """Whether the plan stops on the lap after ``lap``."""
    return bool(plan) and plan[0][0] == lap + 1


def plan_time(
    setup: RaceSetup, focus: int, plan: Sequence[tuple[int, str]]
) -> tuple[float, float]:
    """Tyre time and expected stop losses of a plan to the flag, seconds."""
    state, table = setup.state, setup.tyre_table
    if state is None or table is None:
        raise ValueError("the optimiser needs a mid-race setup with a tyre table")
    tyre = pit = 0.0
    start, age = state.lap, state.tyre_age[focus]
    compound = setup.cars[focus].strategy[0].compound
    for lap, fitted in (*plan, (setup.laps, "")):
        values = np.asarray(table[compound])
        ages = np.minimum(np.arange(lap - start) + int(age), values.size - 1)
        tyre += float(values[ages].sum())
        if fitted:
            neutral = state.neutral != GREEN and lap <= state.lap + state.neutral_laps
            factor = setup.neutral_pit_factor(state.neutral) if neutral else 1.0
            pit += setup.pit_loss_s * factor
            start, age, compound = lap, setup.new_set_age, fitted
    return tyre, pit


def preselect(
    setup: RaceSetup, focus: int, plans: Sequence[tuple[tuple[int, str], ...]], keep: int
) -> list[tuple[tuple[int, str], ...]]:
    """The best plan per next stop lap and compound, then the ``keep`` best of those.

    The best plan of stopping now on each compound always stays, so the immediate
    decision is always compared.
    """
    cost = {p: sum(plan_time(setup, focus, p)) for p in plans}
    best: dict[tuple[int, str] | None, tuple[tuple[int, str], ...]] = {}
    for plan in sorted(plans, key=lambda p: cost[p]):
        best.setdefault(plan[0] if plan else None, plan)
    ranked = sorted(best.values(), key=lambda p: cost[p])
    now = (setup.state.lap if setup.state else 0) + 1
    forced = [p for p in ranked if not p or p[0][0] == now]
    rest = [p for p in ranked if p not in forced]
    return forced + rest[: max(0, keep - len(forced))]


def points_of(positions: np.ndarray) -> np.ndarray:
    """Championship points of finishing positions."""
    table = np.zeros(int(positions.max()) + 1)
    table[1 : len(RACE_POINTS) + 1] = RACE_POINTS[: max(0, table.size - 1)]
    return np.asarray(table[positions], dtype=np.float64)


def call_of(plan: Plan, lap: int) -> str | None:
    """The tyre to stop for on the lap after ``lap``; ``None`` = stay out."""
    return plan[0][1] if stops_next(plan, lap) else None


def _go_on() -> None:
    """Nothing to check."""


class Optimiser:
    """Compares plans of one car on a mid-race setup (see the module docstring).

    Args:
        setup: The race now; every car but ``focus`` should follow the stop policy
            (:func:`apex.simulation.snapshot.with_stop_policy`).
        focus: The car to decide for.
        config: Settings.
        check: Called before every simulation; raises to give up.
    """

    def __init__(
        self,
        setup: RaceSetup,
        focus: str,
        config: OptimiserConfig | None = None,
        check: Callable[[], None] = _go_on,
    ) -> None:
        """Prepare the setup: planned stops are exact and react to new safety cars."""
        if setup.state is None or setup.tyre_table is None:
            raise ValueError("the optimiser needs a mid-race setup with a tyre table")
        self.config = config or OptimiserConfig()
        self.setup = replace(setup, stop_sd_laps=0.0, sc_pit_window=self.config.reaction_laps)
        self.state = setup.state
        self.drivers = [c.driver_id for c in setup.cars]
        if focus not in self.drivers:
            raise LookupError(f"{focus} is not running")
        self.check = check
        self.focus = focus
        self.k = self.drivers.index(focus)
        running = [t for t in self.state.race_time_s if np.isfinite(t)]
        self.position = 1 + sum(t < self.state.race_time_s[self.k] for t in running)

    def strategy(self, plan: Sequence[tuple[int, str]]) -> tuple[Stint, ...]:
        """The plan as stints, padded to a common length."""
        stints = [self.setup.cars[self.k].strategy[0], *(Stint(lap, c) for lap, c in plan)]
        pad = [Stint(NEVER + i, stints[-1].compound) for i in range(PLAN_LENGTH - len(stints))]
        return tuple(stints + pad)

    def _allowing(self, tyre: str | None, setup: RaceSetup | None = None) -> RaceSetup:
        """The race in which our car stops once more under a new safety car or VSC."""
        base = setup or self.setup
        first, last = self.state.lap + 1, base.laps - LAPS_AFTER_CHEAP_STOP
        if tyre is None or first > last:
            return base
        rule = NeutralRule(first, last, tyre, extra=True, yields=True)
        cars = list(base.cars)
        cars[self.k] = replace(cars[self.k], neutral_rule=rule)
        return replace(base, cars=tuple(cars))

    def cheap_stops(self, plans: Sequence[Plan]) -> dict[Plan, str | None]:
        """For each plan the tyre of the extra stop worth most under a safety car, if any."""
        tyres = self.config.cheap_stops
        if not tyres or not plans:
            return dict.fromkeys(plans)
        n, options = self.config.cheap_iterations, (None, *tyres)
        found = self._map(lambda t: self.run_many(plans, n, self._allowing(t)), options)
        scores = {
            t: {p: self.score(v[p]) for p in plans} for t, v in zip(options, found, strict=True)
        }
        return {p: max(options, key=lambda t: scores[t][p]) for p in plans}

    def run(
        self,
        plan: Sequence[tuple[int, str]],
        iterations: int,
        setup: RaceSetup | None = None,
        trace: bool = False,
    ) -> SimulationResult:
        """Simulate one plan to the flag."""
        self.check()
        base = (setup or self.setup).with_strategies({self.focus: self.strategy(plan)})
        return simulate(base, iterations, self.config.seed, trace=trace)

    def run_many(
        self,
        plans: Sequence[tuple[tuple[int, str], ...]],
        iterations: int,
        setup: RaceSetup | None = None,
    ) -> dict[tuple[tuple[int, str], ...], np.ndarray]:
        """Value of each simulated finish of every plan, from one simulation."""
        self.check()
        variants = [{self.focus: self.strategy(p)} for p in plans]
        result = simulate(setup or self.setup, iterations, self.config.seed, variants=variants)
        blocks = result.position[:, self.k].reshape(len(plans), iterations)
        return {p: self.utility(blocks[i]) for i, p in enumerate(plans)}

    def _map(self, function: Callable[[Any], Any], items: Sequence[Any]) -> list[Any]:
        with ThreadPoolExecutor(max(1, self.config.threads)) as pool:
            return list(pool.map(function, items))

    def utility(self, positions: np.ndarray) -> np.ndarray:
        """Value of each simulated finish."""
        return points_of(positions) - self.config.position_weight * positions

    def score(self, utility: np.ndarray) -> float:
        """The objective over simulated values."""
        mean = float(utility.mean())
        risk = self.config.risk_weight
        return mean if risk == 0 else (1 - risk) * mean + risk * self._worst(utility)

    def _worst(self, values: np.ndarray) -> float:
        n = max(1, round(self.config.risk_share * values.size))
        return float(np.sort(values)[:n].mean())

    def candidates(self, rule_met: bool) -> list[tuple[tuple[int, str], ...]]:
        """The pre-selected plans."""
        car = self.setup.cars[self.k]
        plans = candidate_plans(
            self.state.lap,
            self.setup.laps,
            car.strategy[0].compound,
            self.state.tyre_age[self.k],
            rule_met,
            self.config.stint_limits,
        )
        return preselect(self.setup, self.k, plans, self.config.stages[0][0])

    def options(self, plans: Sequence[Plan], previous: Plan | None = None) -> list[PlanOption]:
        """Successive halving over ``plans``; the finalists, the chosen one first.

        The call of ``previous`` is kept unless clearly beaten. That plan itself is simulated
        only when no finalist makes its call: otherwise it could win by chance alone.
        """
        finalists, lap = self.finalists(plans), self.state.lap
        if previous is not None and all(
            call_of(p, lap) != call_of(previous, lap) for p in finalists
        ):
            finalists.append(previous)
        return self.compare(finalists).ranked(previous)

    def finalists(self, plans: Sequence[Plan]) -> list[Plan]:
        """The plans left for the last round."""
        stages = self.config.stages
        survivors = list(plans)
        for i, (_, iterations) in enumerate(stages[:-1]):
            values = self.run_many(survivors, iterations)
            scores = {p: self.score(v) for p, v in values.items()}
            survivors.sort(key=lambda p: -scores[p])
            # The best immediate stop and the best alternative both stay in.
            now = [p for p in survivors if p and p[0][0] == self.state.lap + 1]
            later = [p for p in survivors if p not in now]
            keep = survivors[: stages[i + 1][0]]
            if self.config.extra_stop_z is not None:
                # The caution rule needs the best plan with fewer stops than the leader.
                fewer = [p for p in survivors if len(p) < len(survivors[0])]
                if fewer and fewer[0] not in keep:
                    keep = [*keep[:-1], fewer[0]]
            survivors = keep + [g[0] for g in (now, later) if g and g[0] not in keep]
        return survivors

    def compare(self, plans: Sequence[Plan]) -> Comparison:
        """The last round: every plan with its numbers."""
        iterations = self.config.stages[-1][1]
        values: dict[tuple[tuple[int, str], ...], np.ndarray] = {}
        rows: dict[tuple[tuple[int, str], ...], dict[str, Any]] = {}
        cheap = self.cheap_stops(plans)
        results = self._map(
            lambda p: self.run(p, iterations, self._allowing(cheap[p]), trace=True), plans
        )
        for plan, result in zip(plans, results, strict=True):
            pos = result.position[:, self.k]
            values[plan] = self.utility(pos)
            points = points_of(pos)
            tyre, pit = plan_time(self.setup, self.k, plan)
            rows[plan] = {
                "points": float(points.mean()),
                "position": float(pos.mean()),
                "p10": float(np.quantile(pos, 0.1)),
                "p90": float(np.quantile(pos, 0.9)),
                "worst_points": self._worst(points),
                "p_lose": float(np.mean(pos > self.position)),
                "p_gain": float(np.mean(pos < self.position)),
                "position_after_stop": self._after_stop(result, plan),
                "tyre_s": tyre,
                "pit_s": pit,
                "cheap_stop": cheap[plan],
            }
        return Comparison(self, values, rows, iterations)

    def _after_stop(
        self, result: SimulationResult, plan: tuple[tuple[int, str], ...]
    ) -> float | None:
        if not plan or result.race_time_by_lap is None:
            return None
        times = result.race_time_by_lap[:, :, min(plan[0][0] + 1, self.setup.laps)]
        mine = times[:, self.k]
        ok = np.isfinite(mine)
        if not ok.any():
            return None
        return float(1 + (times[ok] < mine[ok, None]).sum(axis=1).mean())

    def sensitivity(self, options: Sequence[PlanOption]) -> tuple[SensitivityCase, ...]:
        """Does the choice survive each changed assumption?"""
        best_options = options[: self.config.sensitivity_options]
        plans = [o.plan for o in best_options]
        n = self.config.sensitivity_iterations
        cases = {name: change(self.setup) for name, change in perturbations(self.k).items()}
        alike: dict[str | None, list[Plan]] = {}
        for option in best_options:
            alike.setdefault(option.cheap_stop, []).append(option.plan)

        def values_in(case: RaceSetup) -> dict[Plan, np.ndarray]:
            out: dict[Plan, np.ndarray] = {}
            for tyre, group in alike.items():
                out |= self.run_many(group, n, self._allowing(tyre, case))
            return out

        found = self._map(values_in, list(cases.values()))
        out = []
        for name, values in zip(cases, found, strict=True):
            scores = {p: self.score(v) for p, v in values.items()}
            best = max(scores, key=lambda p: scores[p])
            chosen = plans[0]
            difference = values[best] - values[chosen]
            se = float(difference.std() / np.sqrt(difference.size))
            regret = scores[best] - scores[chosen]
            out.append(SensitivityCase(name, best, regret, regret > self.config.tie_z * se))
        return tuple(out)

    def decide(
        self,
        rule_met: bool,
        context: Sequence[str] = (),
        sensitivity: bool = True,
        previous: Plan | None = None,
    ) -> Decision:
        """Candidates, simulation rounds, the choice and its sensitivity.

        ``previous`` is the plan advised before (:func:`carried` is applied to it).
        """
        plans = self.candidates(rule_met)
        if previous is not None:
            previous = carried(
                previous,
                self.state.lap,
                self.setup.laps,
                self.setup.cars[self.k].strategy[0].compound,
                self.state.tyre_age[self.k],
                rule_met,
                self.config.stint_limits,
            )
        options = self.options(plans, previous)
        return Decision(
            driver_id=self.focus,
            lap=self.state.lap,
            position=self.position,
            action=action_of(options[0].plan, self.state.lap),
            chosen=options[0],
            options=tuple(options),
            context=tuple(context),
            sensitivity=self.sensitivity(options) if sensitivity else (),
            candidates=len(plans),
            previous=previous,
        )


@dataclass(frozen=True)
class Comparison:
    """The last round of a decision, before one plan is chosen."""

    optimiser: Optimiser
    values: dict[Plan, np.ndarray]
    rows: dict[Plan, dict[str, Any]]
    iterations: int

    def choice(
        self,
        previous: Plan | None = None,
        among: Sequence[Plan] | None = None,
        margin: float | None = None,
        z: float | None = None,
    ) -> Plan:
        """The best plan, or the best one with the call of ``previous`` unless clearly beaten.

        Args:
            previous: The plan advised before.
            among: Plans allowed (default: all). ``previous`` itself joins them only when
                none of them makes its call.
            margin: Instead of :attr:`OptimiserConfig.keep_margin`.
            z: Instead of :attr:`OptimiserConfig.keep_z`.
        """
        config, lap = self.optimiser.config, self.optimiser.state.lap

        def score(plan: Plan) -> float:
            return self.optimiser.score(self.values[plan])

        allowed = list(self.values if among is None else among)
        if previous is None:
            return self._cautious(allowed)
        call = call_of(previous, lap)
        if all(call_of(p, lap) != call for p in allowed):
            allowed.append(previous)
        best = self._cautious(allowed)
        held = max((p for p in allowed if call_of(p, lap) == call), key=score)
        needed = config.keep_margin if margin is None else margin
        noise = (config.keep_z if z is None else z) * self._se(best, held)
        return best if score(best) - score(held) > max(needed, noise) else held

    def _cautious(self, plans: Sequence[Plan]) -> Plan:
        """The best plan; one with more stops only if clearly better (``extra_stop_z``)."""

        def score(plan: Plan) -> float:
            return self.optimiser.score(self.values[plan])

        best, z = max(plans, key=score), self.optimiser.config.extra_stop_z
        while z is not None:
            fewer = [p for p in plans if len(p) < len(best)]
            if not fewer:
                break
            other = max(fewer, key=score)
            if score(best) - score(other) > z * self._se(best, other):
                break
            best = other
        return best

    def _se(self, a: Plan, b: Plan) -> float:
        difference = self.values[a] - self.values[b]
        return float(difference.std() / np.sqrt(difference.size))

    def ranked(self, previous: Plan | None = None) -> list[PlanOption]:
        """Every plan compared with the chosen one, which comes first."""
        score = self.optimiser.score
        chosen = self.choice(previous)
        order = sorted(self.values, key=lambda p: (p != chosen, -score(self.values[p])))
        out = []
        for plan in order:
            gap = score(self.values[plan]) - score(self.values[chosen])
            se = self._se(plan, chosen)
            out.append(
                PlanOption(
                    plan=plan,
                    score=score(self.values[plan]),
                    gap_to_best=gap,
                    gap_se=se,
                    tie=abs(gap) <= self.optimiser.config.tie_z * se,
                    iterations=self.iterations,
                    **self.rows[plan],
                )
            )
        return out


def perturbations(focus: int) -> dict[str, Callable[[RaceSetup], RaceSetup]]:
    """Changed assumptions for the sensitivity analysis."""

    def pit(factor: float) -> Callable[[RaceSetup], RaceSetup]:
        def change(s: RaceSetup) -> RaceSetup:
            extra = (factor - 1.0) * s.pit_loss_s
            return replace(
                s,
                pit_loss_s=s.pit_loss_s + extra,
                pit_low_s=s.pit_low_s + extra,
                pit_high_s=s.pit_high_s + extra,
            )

        return change

    def wear(factor: float) -> Callable[[RaceSetup], RaceSetup]:
        def change(s: RaceSetup) -> RaceSetup:
            table = {
                c: tuple(v[1] + factor * (x - v[1]) for x in v)
                for c, v in (s.tyre_table or {}).items()
            }
            return replace(s, tyre_table=table)

        return change

    def pace(sign: float) -> Callable[[RaceSetup], RaceSetup]:
        def change(s: RaceSetup) -> RaceSetup:
            car = s.cars[focus]
            faster = replace(car, pace_pct=car.pace_pct - sign * car.pace_sd_pct)
            return replace(s, cars=(*s.cars[:focus], faster, *s.cars[focus + 1 :]))

        return change

    def hazard(factor: float) -> Callable[[RaceSetup], RaceSetup]:
        def change(s: RaceSetup) -> RaceSetup:
            return replace(
                s,
                hazard_green=tuple(min(1.0, factor * h) for h in s.hazard_green),
                hazard_restart=tuple(min(1.0, factor * h) for h in s.hazard_restart),
            )

        return change

    def passing(shift: float) -> Callable[[RaceSetup], RaceSetup]:
        def change(s: RaceSetup) -> RaceSetup:
            curve = replace(s.pass_curve, constant=s.pass_curve.constant + shift)
            return replace(s, pass_curve=curve)

        return change

    return {
        "pit loss 10 % lower": pit(0.9),
        "pit loss 10 % higher": pit(1.1),
        "tyre wear 25 % lower": wear(0.75),
        "tyre wear 25 % higher": wear(1.25),
        "car faster than estimated": pace(1.0),
        "car slower than estimated": pace(-1.0),
        "no further safety car": hazard(0.0),
        "safety car twice as likely": hazard(2.0),
        "overtaking harder": passing(-0.7),
        "overtaking easier": passing(0.7),
    }


CLEAN_AIR_S, BATTLE_S, TRAIN_S, OFFSET_LAPS = 3.0, 1.5, 5.0, 8.0


def race_context(snapshot: RaceSnapshot, driver_id: str) -> tuple[str, ...]:
    """What kind of situation the car is in, from the race state alone."""
    car = snapshot.car(driver_id)
    ahead = [c for c in snapshot.cars if c.position < car.position]
    behind = [c for c in snapshot.cars if c.position > car.position]
    gap_ahead = min((car.race_time_s - c.race_time_s for c in ahead), default=np.inf)
    gap_behind = min((c.race_time_s - car.race_time_s for c in behind), default=np.inf)
    out = []
    if snapshot.track_status != "green":
        out.append(snapshot.track_status)
    if gap_ahead > CLEAN_AIR_S:
        out.append("clean air")
    if sum(car.race_time_s - c.race_time_s <= TRAIN_S for c in ahead) >= 2:
        out.append("traffic ahead")
    if gap_ahead <= BATTLE_S:
        out.append("attacking")
    if gap_behind <= BATTLE_S:
        out.append("defending")
    near = [c for c in (*ahead, *behind) if abs(c.race_time_s - car.race_time_s) <= TRAIN_S]
    if near:
        offset = car.tyre_age - float(np.mean([c.tyre_age for c in near]))
        if offset >= OFFSET_LAPS:
            out.append("older tyres than nearby cars")
        elif offset <= -OFFSET_LAPS:
            out.append("fresher tyres than nearby cars")
    if not car.compound_rule_met:
        out.append("second compound still needed")
    if snapshot.total_laps - snapshot.lap <= 0.25 * snapshot.total_laps:
        out.append("late race")
    return tuple(out)


__all__ = [
    "MAX_STINT",
    "PRESENT_LIMITS",
    "Comparison",
    "Decision",
    "Limits",
    "Optimiser",
    "OptimiserConfig",
    "PlanOption",
    "SensitivityCase",
    "action_of",
    "call_of",
    "candidate_plans",
    "carried",
    "perturbations",
    "plan_time",
    "points_of",
    "preselect",
    "race_context",
    "stops_next",
]
