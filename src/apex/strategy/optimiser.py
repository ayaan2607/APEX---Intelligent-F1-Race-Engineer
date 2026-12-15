"""M05 context-aware pit decisions for one car (decisions X2-X4).

At the end of a lap the optimiser asks: stop now (on which tyre), or stay out until
which lap? It compares whole plans for the rest of the race but only the next
decision is meant to be carried out; it is evaluated again when the race changes.

1. **Candidates** (:func:`candidate_plans`): up to two more stops, over a grid of
   laps and the three dry compounds, that satisfy the two-compound rule and keep
   every stint within :data:`MAX_STINT`.
2. **Pre-selection** by a closed-form time (tyre wear plus stop losses), keeping the
   best plan for each next stop lap and compound. Traffic is ignored here.
3. **Successive halving**: the survivors are simulated to the flag with common random
   numbers, more iterations for fewer plans. Rivals follow the stop policy, so they
   react to safety cars and to undercuts. The focus car brings a planned stop
   forward when a safety car or VSC comes out near it.
4. **Objective**: expected championship points minus a small weight per position (so
   places outside the points still count), optionally averaged with the mean of the
   worst outcomes (CVaR) for a risk-averse choice.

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
from apex.simulation.engine import GREEN, RaceSetup, SimulationResult, Stint, simulate
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.pit_window import NEVER

COMPOUNDS = ("soft", "medium", "hard")
MAX_STINT = {"soft": 20, "medium": 42, "hard": 55}
"""Longest stint considered. The tyre curve has no cliff, so longer stints would look
better than anyone has shown them to be. Medium and hard: about the longest usual
stints of 2023-2024. Soft: shorter than the longest seen, because the curve flatters
long soft stints; chosen from 12, 20 and 30 laps on 2023-2024 (decision X3)."""
MIN_STINT = 5
FIRST_OFFSETS = (1, 2, 3, 4, 6, 8, 10, 13, 16, 20, 25, 30, 36, 42, 50)
SECOND_STEP = 4
PLAN_LENGTH = 4
"""Common length of the focus car's strategy, so that every plan shares its draws."""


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
        sensitivity_iterations: Simulations per plan and changed assumption.
        sensitivity_options: How many of the best plans each changed assumption compares.
        threads: Simulations run side by side (the results do not depend on it).
        tie_z: Differences below this many standard errors are ties.
    """

    stages: tuple[tuple[int, int], ...] = ((16, 100), (6, 400), (4, 2000))
    position_weight: float = 0.05
    risk_weight: float = 0.0
    risk_share: float = 0.2
    reaction_laps: int = 10
    tie_z: float = 2.0
    seed: int = 7
    sensitivity_iterations: int = 300
    sensitivity_options: int = 3
    threads: int = 4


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
        gap_to_best: Score difference to the best plan (0 for the best, else < 0).
        gap_se: Standard error of that difference.
        tie: The difference is within noise.
        iterations: Simulations behind the numbers.
        tyre_s: Tyre time of the plan to the flag (closed form), seconds.
        pit_s: Expected stop losses of the plan, seconds.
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
) -> list[tuple[tuple[int, str], ...]]:
    """Every feasible plan on the grid (see the module docstring)."""
    last = total_laps - 1
    plans: list[tuple[tuple[int, str], ...]] = []

    def lasts(tyre: str, laps: float) -> bool:
        return laps <= MAX_STINT[tyre]

    left = total_laps - lap
    if rule_met and lasts(compound, tyre_age + left):
        plans.append(())
    first_laps = [lap + k for k in FIRST_OFFSETS if lap + k <= last]
    # An old tyre may already be past the limit: then the next laps stay possible.
    reach = max(MAX_STINT[compound], tyre_age + 3)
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
            pit += setup.pit_loss_s * (setup.pit_neutral_factor if neutral else 1.0)
            start, age, compound = lap, 1.0, fitted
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


class Optimiser:
    """Compares plans of one car on a mid-race setup (see the module docstring).

    Args:
        setup: The race now; every car but ``focus`` should follow the stop policy
            (:func:`apex.simulation.snapshot.with_stop_policy`).
        focus: The car to decide for.
        config: Settings.
    """

    def __init__(
        self, setup: RaceSetup, focus: str, config: OptimiserConfig | None = None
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
        self.focus = focus
        self.k = self.drivers.index(focus)
        running = [t for t in self.state.race_time_s if np.isfinite(t)]
        self.position = 1 + sum(t < self.state.race_time_s[self.k] for t in running)

    def strategy(self, plan: Sequence[tuple[int, str]]) -> tuple[Stint, ...]:
        """The plan as stints, padded to a common length."""
        stints = [self.setup.cars[self.k].strategy[0], *(Stint(lap, c) for lap, c in plan)]
        pad = [Stint(NEVER + i, stints[-1].compound) for i in range(PLAN_LENGTH - len(stints))]
        return tuple(stints + pad)

    def run(
        self,
        plan: Sequence[tuple[int, str]],
        iterations: int,
        setup: RaceSetup | None = None,
        trace: bool = False,
    ) -> SimulationResult:
        """Simulate one plan to the flag."""
        base = (setup or self.setup).with_strategies({self.focus: self.strategy(plan)})
        return simulate(base, iterations, self.config.seed, trace=trace)

    def run_many(
        self,
        plans: Sequence[tuple[tuple[int, str], ...]],
        iterations: int,
        setup: RaceSetup | None = None,
    ) -> dict[tuple[tuple[int, str], ...], np.ndarray]:
        """Value of each simulated finish of every plan, from one simulation."""
        variants = (self.focus, [self.strategy(p) for p in plans])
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
        )
        return preselect(self.setup, self.k, plans, self.config.stages[0][0])

    def options(self, plans: Sequence[tuple[tuple[int, str], ...]]) -> list[PlanOption]:
        """Successive halving over ``plans``; the finalists, best first."""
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
            survivors = keep + [g[0] for g in (now, later) if g and g[0] not in keep]
        return self._final(survivors, stages[-1][1])

    def _final(
        self, plans: Sequence[tuple[tuple[int, str], ...]], iterations: int
    ) -> list[PlanOption]:
        values: dict[tuple[tuple[int, str], ...], np.ndarray] = {}
        rows: dict[tuple[tuple[int, str], ...], dict[str, Any]] = {}
        for plan, result in zip(
            plans, self._map(lambda p: self.run(p, iterations, trace=True), plans), strict=True
        ):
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
            }
        order = sorted(plans, key=lambda p: -self.score(values[p]))
        best = order[0]
        out = []
        for plan in order:
            difference = values[plan] - values[best]
            gap = self.score(values[plan]) - self.score(values[best])
            se = float(difference.std() / np.sqrt(difference.size))
            out.append(
                PlanOption(
                    plan=plan,
                    score=self.score(values[plan]),
                    gap_to_best=gap,
                    gap_se=se,
                    tie=abs(gap) <= self.config.tie_z * se,
                    iterations=iterations,
                    **rows[plan],
                )
            )
        return out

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
        plans = [o.plan for o in options[: self.config.sensitivity_options]]
        n = self.config.sensitivity_iterations
        cases = {name: change(self.setup) for name, change in perturbations(self.k).items()}
        found = self._map(lambda case: self.run_many(plans, n, case), list(cases.values()))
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
        self, rule_met: bool, context: Sequence[str] = (), sensitivity: bool = True
    ) -> Decision:
        """Candidates, simulation rounds, the choice and its sensitivity."""
        plans = self.candidates(rule_met)
        options = self.options(plans)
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
        )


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
    "Decision",
    "Optimiser",
    "OptimiserConfig",
    "PlanOption",
    "SensitivityCase",
    "action_of",
    "candidate_plans",
    "perturbations",
    "plan_time",
    "points_of",
    "preselect",
    "race_context",
]
