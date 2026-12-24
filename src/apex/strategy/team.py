"""M07 joint pit decisions for two teammates (decision T2).

1. **Separate:** each car is decided for alone, exactly as by the M05 optimiser (the
   teammate is just another car that follows the stop policy, no shared pit box).
2. **Pairs:** every combination of the two cars' best plans, plus each car's best
   immediate stop made one or two laps later, so that a short stagger is compared with
   stopping together. The pair of separate choices is always one of them.
3. **Simulation:** pairs are simulated to the flag with common random numbers, both cars
   on their plans and the pit box shared, more iterations for fewer pairs.
4. **Objective:** the sum of both cars' expected points (minus the small weight per
   place of M05), optionally with a higher weight for one driver.
5. **Driver limit:** a pair is allowed only if neither car's own objective falls more than
   :attr:`TeamConfig.driver_limit` below what it gets in the separate pair.
6. **Choice:** the best allowed pair, if its gain over the separate pair is beyond
   simulation noise; otherwise the separate pair ("no gain from coordinating").
7. **Steadiness** (decision V3): the calls advised before, what both cars do on the next lap, are
   kept unless a pair with other calls is clearly better.

Every number is a prediction of a model. Dry, uninterrupted racing only. Team orders and
position swaps are not modelled: the sources do not record them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

import numpy as np

from apex.simulation.engine import RaceSetup, Stint, simulate
from apex.strategy.optimiser import (
    Decision,
    Optimiser,
    OptimiserConfig,
    Plan,
    action_of,
    call_of,
    carried,
    perturbations,
    points_of,
)

Pair = tuple[Plan, Plan]
SHIFTS = (1, 2)
"""An immediate stop is also tried this many laps later."""


@dataclass(frozen=True)
class TeamConfig:
    """Settings of one team decision.

    Attributes:
        optimiser: Settings of the separate decisions, the objective and the seed.
        stages: ``(pairs kept, iterations)`` per round; the last one gives the numbers.
        driver_limit: Objective points one car may lose for the team.
        weights: Weight per driver in the team objective (default 1 each).
        sensitivity_iterations: Simulations per pair and changed assumption.
    """

    optimiser: OptimiserConfig = field(default_factory=OptimiserConfig)
    stages: tuple[tuple[int, int], ...] = ((64, 100), (10, 400), (3, 2000))
    driver_limit: float = 0.5
    weights: Mapping[str, float] = field(default_factory=dict)
    sensitivity_iterations: int = 300


@dataclass(frozen=True)
class CarOutcome:
    """One car under one pair of plans.

    Attributes:
        plan: Planned stops.
        points: Expected championship points.
        position: Expected finishing position.
        change: Own objective against the separate pair (negative = it pays for the team).
    """

    driver_id: str
    plan: Plan
    action: str
    points: float
    position: float
    change: float


@dataclass(frozen=True)
class PairOption:
    """One pair of plans and its simulated result.

    Attributes:
        kind: ``stop together``, ``staggered``, ``one stops`` or ``both stay out``, from
            the next stops.
        cars: Both cars, in the order of the decision.
        points: Expected points of the team.
        gain: Team objective against the separate pair.
        gain_se: Standard error of that gain.
        allowed: Both cars stay within the driver limit.
        separate: This is the pair of separate decisions.
    """

    kind: str
    cars: tuple[CarOutcome, CarOutcome]
    points: float
    gain: float
    gain_se: float
    allowed: bool
    separate: bool

    @property
    def pair(self) -> Pair:
        """Both plans."""
        return self.cars[0].plan, self.cars[1].plan


@dataclass(frozen=True)
class TeamDecision:
    """The recommendation for both cars at the end of :attr:`lap`."""

    drivers: tuple[str, str]
    lap: int
    positions: tuple[int, int]
    chosen: PairOption
    options: tuple[PairOption, ...]
    separate: tuple[Decision, Decision]
    sensitivity: tuple[tuple[str, float], ...] = ()
    """Gain of the chosen pair over the separate one under each changed assumption."""
    candidates: int = 0
    kept: tuple[float, float] | None = None
    """When the calls made before were kept against a better scoring one: how much better
    that one is for the team, and the standard error."""

    @property
    def coordinated(self) -> bool:
        """The team does better by not following the two separate decisions."""
        return not self.chosen.separate


def kind_of(pair: Pair) -> str:
    """How the next stops of the two cars relate."""
    first = [p[0][0] if p else None for p in pair]
    if first == [None, None]:
        return "both stay out"
    if None in first:
        return "one stops"
    return "stop together" if first[0] == first[1] else "staggered"


def delayed(plans: Sequence[Plan], lap: int) -> list[Plan]:
    """The best plan that stops at once, with that stop one or two laps later."""
    now = next((p for p in plans if p and p[0][0] == lap + 1), None)
    if now is None:
        return []
    out = []
    for shift in SHIFTS:
        plan = ((lap + 1 + shift, now[0][1]), *now[1:])
        if len(plan) == 1 or plan[1][0] > plan[0][0] + 1:
            out.append(plan)
    return out


class TeamOptimiser:
    """Compares pairs of plans of two teammates (see the module docstring).

    Args:
        setup: The race now; every car follows the stop policy, cars carry their
            :attr:`~apex.simulation.engine.CarSetup.team`, and
            :attr:`~apex.simulation.engine.RaceSetup.double_stop_s` is set.
        drivers: The two teammates.
        config: Settings.
        check: Called before every round of simulations; raises to give up.

    Raises:
        LookupError: when one of them is not running.
        ValueError: when they are not teammates in the setup.
    """

    def __init__(
        self,
        setup: RaceSetup,
        drivers: tuple[str, str],
        config: TeamConfig | None = None,
        check: Callable[[], None] = lambda: None,
    ) -> None:
        """Free both cars from the stop policy and prepare the separate decisions."""
        self.config = config or TeamConfig()
        self.check = check
        self.drivers = drivers
        names = [c.driver_id for c in setup.cars]
        missing = [d for d in drivers if d not in names]
        if missing:
            raise LookupError(f"{', '.join(missing)} not running")
        self.k = (names.index(drivers[0]), names.index(drivers[1]))
        teams = {setup.cars[k].team for k in self.k}
        if len(teams) != 1 or None in teams or drivers[0] == drivers[1]:
            raise ValueError(f"{drivers[0]} and {drivers[1]} are not teammates")
        alone = replace(setup, double_stop_s=0.0)
        # The rule against extra stops (Milestone 36) was only tested on one car alone.
        options = replace(self.config.optimiser, extra_stop_z=None)
        self.single = (
            Optimiser(_free(alone, (drivers[0],)), drivers[0], options, check),
            Optimiser(_free(alone, (drivers[1],)), drivers[1], options, check),
        )
        self.setup = replace(
            _free(setup, drivers), stop_sd_laps=0.0, sc_pit_window=options.reaction_laps
        )
        self.lap = self.single[0].state.lap

    def simulate_pairs(
        self, pairs: Sequence[Pair], iterations: int, setup: RaceSetup | None = None
    ) -> np.ndarray:
        """Finishing positions ``[pair, iteration, car]`` with common random numbers."""
        self.check()
        variants = [
            {d: s.strategy(p) for d, s, p in zip(self.drivers, self.single, pair, strict=True)}
            for pair in pairs
        ]
        seed, threads = self.config.optimiser.seed, max(1, self.config.optimiser.threads)

        def run(part: list[dict[str, tuple[Stint, ...]]]) -> np.ndarray:
            result = simulate(setup or self.setup, iterations, seed, variants=part)
            return result.position[:, list(self.k)].reshape(len(part), iterations, 2)

        size = -(-len(variants) // threads)
        parts = [variants[i : i + size] for i in range(0, len(variants), size)]
        with ThreadPoolExecutor(threads) as pool:
            return np.concatenate(list(pool.map(run, parts)))

    def _values(self, positions: np.ndarray) -> np.ndarray:
        """Unweighted objective of each car in each simulated finish."""
        return np.asarray(points_of(positions) - self.config.optimiser.position_weight * positions)

    def _judge(self, positions: np.ndarray, base: int) -> tuple[np.ndarray, ...]:
        """Per pair: team gain, its standard error, each car's change, allowed."""
        single, weights = self.single[0], self.config.weights
        values = self._values(positions)
        weight = np.array([weights.get(d, 1.0) for d in self.drivers])
        team = (values * weight).sum(axis=2)
        gain = np.array([single.score(t) for t in team]) - single.score(team[base])
        se = (team - team[base]).std(axis=1) / np.sqrt(team.shape[1])
        change = values.mean(axis=1) - values[base].mean(axis=0)
        allowed = (change >= -self.config.driver_limit).all(axis=1)
        allowed[base] = True
        return gain, se, change, allowed

    def pairs(self, separate: tuple[Decision, Decision]) -> list[Pair]:
        """The separate pair first, then every other combination."""
        pools = []
        for decision in separate:
            plans = [o.plan for o in decision.options]
            pools.append(list(dict.fromkeys([*plans, *delayed(plans, self.lap)])))
        both = [(a, b) for a in pools[0] for b in pools[1]]
        return sorted(both, key=lambda p: p != (pools[0][0], pools[1][0]))

    def _calls(self, pair: Pair) -> tuple[str | None, str | None]:
        """What both cars do on the next lap."""
        return call_of(pair[0], self.lap), call_of(pair[1], self.lap)

    def _carried(self, previous: Pair | None, rule_met: tuple[bool, bool]) -> Pair | None:
        """The pair advised before, as far as both cars can still drive it."""
        if previous is None:
            return None
        out = []
        for single, plan, met in zip(self.single, previous, rule_met, strict=True):
            compound = single.setup.cars[single.k].strategy[0].compound
            age = single.state.tyre_age[single.k]
            limits = self.config.optimiser.stint_limits
            found = carried(plan, self.lap, self.setup.laps, compound, age, met, limits)
            if found is None:
                return None
            out.append(found)
        return out[0], out[1]

    def decide(
        self,
        rule_met: tuple[bool, bool],
        sensitivity: bool = True,
        previous: Pair | None = None,
    ) -> TeamDecision:
        """Separate decisions, pairs, the choice and its sensitivity.

        ``previous`` is the pair of plans advised before.
        """
        with ThreadPoolExecutor(min(2, max(1, self.config.optimiser.threads))) as pool:
            one, two = pool.map(
                lambda s, met: s.decide(met, sensitivity=False), self.single, rule_met
            )
        separate = (one, two)
        survivors = self.pairs(separate)
        count, base = len(survivors), survivors[0]
        for i, (_, iterations) in enumerate(self.config.stages[:-1]):
            gain, _, _, allowed = self._judge(self.simulate_pairs(survivors, iterations), 0)
            order = sorted(range(1, len(survivors)), key=lambda p: (not allowed[p], -gain[p]))
            keep = self.config.stages[i + 1][0]
            survivors = [base, *(survivors[p] for p in order[: keep - 1])]
        before = self._carried(previous, rule_met)
        calls = None if before is None else self._calls(before)
        # As for one car: an old pair that makes the same calls could win by chance alone.
        if before is not None and all(self._calls(p) != calls for p in survivors):
            survivors.append(before)
        options, team = self._final(survivors, self.config.stages[-1][1])
        best = max((o for o in options if o.allowed), key=lambda o: o.gain)
        plain = next(o for o in options if o.separate)
        clear = best.gain > self.config.optimiser.tie_z * best.gain_se
        chosen = best if clear else plain
        kept = None
        same = [o for o in options if o.allowed and self._calls(o.pair) == calls]
        if same and self._calls(chosen.pair) != calls:
            held = max(same, key=lambda o: o.gain)
            config, single = self.config.optimiser, self.single[0]
            mine, other = team[options.index(chosen)], team[options.index(held)]
            better = single.score(mine) - single.score(other)
            se = float((mine - other).std() / np.sqrt(mine.size))
            if better <= max(config.keep_margin, config.keep_z * se):
                chosen, kept = held, (better, se)
        ranked = sorted(options, key=lambda o: (o is not chosen, not o.allowed, -o.gain))
        return TeamDecision(
            drivers=self.drivers,
            lap=self.lap,
            positions=(self.single[0].position, self.single[1].position),
            chosen=chosen,
            options=tuple(ranked),
            separate=separate,
            sensitivity=self._sensitivity(chosen, plain)
            if sensitivity and chosen is not plain
            else (),
            candidates=count,
            kept=kept,
        )

    def _final(
        self, pairs: Sequence[Pair], iterations: int
    ) -> tuple[list[PairOption], np.ndarray]:
        """Every pair with its numbers, and the team's value in each simulated finish."""
        positions = self.simulate_pairs(pairs, iterations)
        weight = np.array([self.config.weights.get(d, 1.0) for d in self.drivers])
        team = (self._values(positions) * weight).sum(axis=2)
        gain, se, change, allowed = self._judge(positions, 0)
        points = points_of(positions).mean(axis=1)
        places = positions.mean(axis=1)

        def car(i: int, j: int) -> CarOutcome:
            plan = pairs[i][j]
            return CarOutcome(
                self.drivers[j],
                plan,
                action_of(plan, self.lap),
                float(points[i, j]),
                float(places[i, j]),
                float(change[i, j]),
            )

        options = [
            PairOption(
                kind=kind_of(pair),
                cars=(car(i, 0), car(i, 1)),
                points=float(points[i].sum()),
                gain=float(gain[i]),
                gain_se=float(se[i]),
                allowed=bool(allowed[i]),
                separate=i == 0,
            )
            for i, pair in enumerate(pairs)
        ]
        return options, team

    def _sensitivity(self, chosen: PairOption, plain: PairOption) -> tuple[tuple[str, float], ...]:
        cases = {}
        for driver, k in zip(self.drivers, self.k, strict=True):
            for name, change in perturbations(k).items():
                own = name.startswith("car ")
                cases[f"{driver} {name[4:]}" if own else name] = change
        out = []
        for name, change in cases.items():
            positions = self.simulate_pairs(
                [plain.pair, chosen.pair],
                self.config.sensitivity_iterations,
                change(self.setup),
            )
            out.append((name, float(self._judge(positions, 0)[0][1])))
        return tuple(out)


def _free(setup: RaceSetup, drivers: Sequence[str]) -> RaceSetup:
    """``drivers`` follow plans instead of the stop policy."""
    cars = tuple(replace(c, policy=c.driver_id not in drivers) for c in setup.cars)
    return replace(setup, cars=cars)


def with_teams(setup: RaceSetup, teams: Mapping[str, str], double_stop_s: float) -> RaceSetup:
    """The setup with every car's team and the shared pit box."""
    cars = tuple(replace(c, team=teams.get(c.driver_id)) for c in setup.cars)
    return replace(setup, cars=cars, double_stop_s=double_stop_s)


__all__ = [
    "CarOutcome",
    "PairOption",
    "TeamConfig",
    "TeamDecision",
    "TeamOptimiser",
    "delayed",
    "kind_of",
    "with_teams",
]
