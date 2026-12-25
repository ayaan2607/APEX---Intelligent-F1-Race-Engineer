"""Parametric race simulator (decision S3), vectorised over Monte Carlo iterations.

A race is described by a :class:`RaceSetup`: per-car pace priors and strategies,
compound parameters, pit loss, the safety-car hazard per lap, the overtaking curve
and the start model. :func:`simulate` runs it.

Each lap, for every iteration at once:

1. **Neutralisation.** A green lap (lap 1 included) may deploy a safety car or VSC (hazard per lap,
   higher in the two laps after a restart); the next ``n`` laps then start
   neutralised, ``n`` drawn from the durations seen in history. Under a safety car
   the field closes up to :attr:`RaceSetup.sc_gap_s` and nobody passes, lap by lap as
   :attr:`RaceSetup.sc_closing` says (at once without it); under a VSC everyone loses the
   same time, so gaps hold.
2. **Lap time.** ``base * (1 + pace/100) + offset[c] + wear[c] * (age - ref_age)
   + fuel * (lap - ref_lap) + noise``; ``pace`` and ``wear`` are drawn once per
   iteration from their priors (uncertainty about the car), the noise per lap.
3. **Pit stops** on the strategy's in-laps (moved per iteration and car by a
   normal draw with :attr:`RaceSetup.stop_sd_laps` when the strategies are only
   assumed, so the forecast carries that uncertainty) add the pit loss (drawn per stop, times
   the neutralisation factor under SC or VSC); the next compound starts at age
   :attr:`RaceSetup.new_set_age`.
   When two teammates stop on one lap the second leaves at least
   :attr:`RaceSetup.double_stop_s` after the first.
   A planned stop within :attr:`RaceSetup.sc_pit_window` laps is brought forward
   when a neutralisation is deployed during the simulation. Cars marked
   :attr:`CarSetup.policy` have no plan: they stop with the probability of
   :attr:`RaceSetup.stop_curve` (tyres, distance left, track status, cover of the car
   behind) and draw the compound from its table.
4. **Passing.** In the order at the start of the lap, a car within
   :attr:`PassCurve.max_gap_s` of the car ahead, neither pitting, on a green lap,
   passes with the overtaking curve's probability; otherwise it is held
   :attr:`RaceSetup.held_gap_s` behind. Pit stops and big gaps change places freely.
5. **Retirements** at a constant rate per lap.

Lap 1 comes from the start model: positions after lap 1, gaps by position, and
lap-1 retirements. All randomness comes from named child streams of one seed, so a
run is reproducible and two setups with the same seed share their random numbers
(common random numbers for strategy comparisons).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from apex.models.protocols import PassCurve, StartPredictor, StopCurve

GREEN, SC, VSC = 0, 1, 2
STREAMS = (
    "start",
    "pace",
    "wear",
    "pit",
    "noise",
    "hazard",
    "duration",
    "passing",
    "retire",
    "strategy",
    # New streams go last: the earlier ones keep their draws.
    "policy",
    "fitting",
)
POLICY_STINTS = 8
"""Room for stops in the arrays when some cars follow the stop policy."""
PASS_MARGIN_S = 0.2


@dataclass(frozen=True, slots=True)
class Stint:
    """One planned stint: the in-lap that ends the previous stint (0 for the start)."""

    lap: int
    compound: str


@dataclass(frozen=True, slots=True)
class NeutralRule:
    """Stop if a safety car or VSC starts between two laps (Milestone 31).

    The rule fires once, on the first lap from :attr:`first` to :attr:`last` that is
    neutralised by a safety car or VSC deployed during the simulation (one in progress
    at the start does not count).

    Attributes:
        first, last: In-laps the rule may fire on.
        compound: The tyre fitted when it fires.
        extra: True: an extra stop, the planned stops stay. False: the next planned stop
            is made now (with :attr:`compound`); if no stop is planned, nothing happens.
        yields: On a lap with a planned stop that stop is made as planned, with its own tyre,
            and the rule is used up. Without it the rule's tyre is fitted.
    """

    first: int
    last: int
    compound: str
    extra: bool = False
    yields: bool = False


@dataclass(frozen=True, slots=True)
class TeamOrder:
    """One car lets its teammate by (Milestone 31, an explicit assumption).

    On the first green lap from :attr:`lap` on, if :attr:`let_by` is the car directly
    ahead of :attr:`driver` and at most :attr:`within_s` ahead, the two swap: ``driver``
    takes ``let_by``'s race time and ``let_by`` falls :attr:`cost_s` behind it. Once only.
    """

    lap: int
    driver: str
    let_by: str
    cost_s: float = 0.5
    within_s: float = 1.0


@dataclass(frozen=True, slots=True)
class CarSetup:
    """One car: identity, grid slot, pace prior and strategy.

    Attributes:
        pace_pct: Expected race pace relative to the field median (% of a lap).
        pace_sd_pct: Uncertainty of that pace (standard deviation, %).
        form_rank: Rank of the car by season form (for the start model).
        strategy: Start compound (lap 0) then each stop's in-lap and compound.
        policy: Stops follow :attr:`RaceSetup.stop_curve` instead of the strategy
            (of which only the first stint is used).
        second_compound: The car has already used two dry compounds.
        reacts: Planned stops may be brought forward
            (:attr:`RaceSetup.sc_pit_window`); False replays real stops exactly.
        retire_lap: Laps completed before a known retirement (replaying a real race).
        team: The car's team, for :attr:`RaceSetup.double_stop_s`.
        neutral_rule: A stop that depends on a safety car or VSC (``None``: none).
    """

    driver_id: str
    grid: int
    pace_pct: float
    pace_sd_pct: float
    form_rank: float
    strategy: tuple[Stint, ...]
    policy: bool = False
    second_compound: bool = False
    reacts: bool = True
    retire_lap: int | None = None
    team: str | None = None
    neutral_rule: NeutralRule | None = None


@dataclass(frozen=True, slots=True)
class RaceState:
    """The race at the end of a lap, to simulate the rest from (decision W1).

    Per-car tuples follow :attr:`RaceSetup.cars`. Each car's strategy then starts
    with its current stint (lap 0, the compound fitted now) followed by stops after
    :attr:`lap`.

    Attributes:
        lap: Laps completed by the leader.
        race_time_s: Each car's race time at its last line crossing, projected to
            the leader's lap (``inf`` for a retired car).
        tyre_age: Tyre age at the start of the next lap.
        stops: Stops made so far.
        neutral: ``GREEN``, ``SC`` or ``VSC`` for the next lap.
        neutral_laps: Laps neutralised from the next one on (0 when green).
        laps_since_neutral: Laps since the last neutralised lap (999 if none).
        sc_laps: Laps already run under the safety car in progress, the one on which it
            came out included (0: none, or not known).
        neutral_first: The neutralisation comes out during the next lap, so cars that follow
            the stop policy stop as on the first lap of one (Milestone 40).
    """

    lap: int
    race_time_s: tuple[float, ...]
    tyre_age: tuple[float, ...]
    stops: tuple[int, ...]
    neutral: int = GREEN
    neutral_laps: int = 0
    laps_since_neutral: int = 999
    sc_laps: int = 0
    neutral_first: bool = False


@dataclass(frozen=True, slots=True)
class RaceSetup:
    """Everything one simulation needs (see the module docstring)."""

    event_id: str
    circuit_id: str
    laps: int
    base_lap_s: float
    lap1_s: float
    cars: tuple[CarSetup, ...]
    compound_offset: dict[str, float]
    wear: dict[str, float]
    wear_sd: dict[str, float]
    fuel_s: float
    ref_age: float
    ref_lap: float
    lap_noise_s: float
    pit_loss_s: float
    pit_low_s: float
    pit_high_s: float
    pit_neutral_factor: float
    hazard_green: tuple[float, ...]
    hazard_restart: tuple[float, ...]
    sc_share: tuple[float, ...]
    sc_durations: tuple[int, ...]
    vsc_durations: tuple[int, ...]
    pass_curve: PassCurve
    start: StartPredictor
    lap1_gaps_s: tuple[float, ...]
    retire_per_lap: float
    sc_lap_factor: float = 1.35
    vsc_lap_factor: float = 1.30
    sc_gap_s: float = 0.8
    held_gap_s: float = 0.4
    sc_pit_window: int = 0
    stop_sd_laps: float = 0.0
    state: RaceState | None = None
    tyre_table: dict[str, tuple[float, ...]] | None = None
    notes: tuple[str, ...] = field(default=())
    stop_curve: StopCurve | None = None
    neutral_schedule: tuple[int, ...] | None = None
    """Known status of each lap (index 0 unused); replaces random deployments."""
    double_stop_s: float = 0.0
    """Shortest time between the pit exits of two teammates who stop on the same lap;
    the second car loses what is missing. 0: no extra loss (the default)."""
    pit_vsc_factor: float | None = None
    """Share of the green loss a stop costs under a VSC; ``None``: the same as under a
    safety car (:attr:`pit_neutral_factor`)."""
    team_orders: tuple[TeamOrder, ...] = ()
    """Cars letting teammates by (none by default)."""
    sc_closing: tuple[float, ...] = ()
    new_set_age: float = 1.0
    """Age of a newly fitted set on its out-lap. The lap data count the laps already done, so 0
    is right; 1 is still the default (:data:`apex.simulation.setup.NEW_SET_AGE`)."""
    """How the field closes up behind a safety car (decision S8): the share of a car's gap
    to the leader beyond the settled :attr:`sc_gap_s` per place that is left after the first
    safety-car lap (the one on which it came out), the second, ...; the last value holds for
    every later lap. Above 1 the gap grows. Empty: closed up at once on the first lap."""
    start_shift_s: np.ndarray | None = field(default=None, compare=False)
    """Time added to each car's :attr:`RaceState.race_time_s` in each simulated race,
    ``[iteration, car]``: how far a followed ghost is from the real car (decision Q11).
    ``None``: every simulated race starts from the same times."""

    def neutral_pit_factor(self, status: int) -> float:
        """Share of the green pit loss a stop costs under ``status`` (``SC`` or ``VSC``)."""
        if status == VSC and self.pit_vsc_factor is not None:
            return self.pit_vsc_factor
        return self.pit_neutral_factor

    def with_strategies(self, strategies: dict[str, tuple[Stint, ...]]) -> RaceSetup:
        """The same race with some cars' strategies replaced."""
        cars = tuple(
            replace(c, strategy=strategies.get(c.driver_id, c.strategy)) for c in self.cars
        )
        return replace(self, cars=cars)


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Outcome of :func:`simulate` (arrays indexed ``[iteration, car]``)."""

    drivers: tuple[str, ...]
    position: np.ndarray
    finish_time_s: np.ndarray
    laps_completed: np.ndarray
    stops: np.ndarray
    sc_count: np.ndarray
    vsc_count: np.ndarray
    seed: int
    deterministic: bool
    race_time_by_lap: np.ndarray | None = None
    """With ``trace``: race time after each lap, ``[iteration, car, lap]`` (inf once
    retired, nan before the simulated laps)."""
    stops_by_lap: np.ndarray | None = None
    """With ``trace``: stops made by the end of each lap, ``[iteration, car, lap]`` (-1 before
    the simulated laps)."""
    tyre_age_by_lap: np.ndarray | None = None
    """With ``trace``: tyre age at the start of the next lap, ``[iteration, car, lap]`` (nan
    before the simulated laps)."""
    compound_by_lap: np.ndarray | None = None
    """With ``trace``: index into :attr:`compounds` of the tyre fitted for the next lap,
    ``[iteration, car, lap]`` (-1 before the simulated laps)."""
    compounds: tuple[str, ...] = ()
    """Names behind :attr:`compound_by_lap`."""
    rule_lap: np.ndarray | None = None
    """When a car has a :class:`NeutralRule`: the in-lap it fired on (-1: it did not)."""


def _streams(seed: int) -> dict[str, np.random.Generator]:
    children = np.random.SeedSequence(seed).spawn(len(STREAMS))
    return {
        name: np.random.default_rng(child) for name, child in zip(STREAMS, children, strict=True)
    }


def _split_normal(
    rng: np.random.Generator, shape: tuple[int, ...], mean: float, low: float, high: float
) -> np.ndarray:
    """Draws whose 10 % and 90 % quantiles are ``low`` and ``high``."""
    z = rng.standard_normal(shape)
    below = (mean - low) / 1.2816
    above = (high - mean) / 1.2816
    return np.asarray(mean + np.where(z < 0, z * below, z * above), dtype=np.float64)


def _by_place(values: np.ndarray, order: np.ndarray) -> np.ndarray:
    """``[iteration, car]`` values as ``[place, iteration]``, each row consecutive."""
    return np.ascontiguousarray(np.take_along_axis(values, order, axis=1).T)


def _closing_shift(cum: np.ndarray, settled_s: float, left: np.ndarray) -> np.ndarray:
    """Time each car gains (negative) or loses on the leader on one safety-car lap.

    Args:
        cum: Race times at the start of the lap ``[iteration, car]`` (inf once retired).
        settled_s: Gap per place of a closed-up field.
        left: Share of the gap beyond the settled one that is left, per iteration.
    """
    running = np.isfinite(cum)
    ranks = np.argsort(np.argsort(cum, axis=1, kind="stable"), axis=1, kind="stable")
    gap = np.where(running, cum, 0.0) - cum.min(axis=1, keepdims=True, initial=np.inf)
    settled = ranks * settled_s
    after = settled + left[:, None] * np.maximum(gap - settled, 0.0)
    return np.where(running, after - gap, 0.0)


def pass_probability(
    curve: PassCurve,
    gap: np.ndarray,
    lap: int,
    since_neutral: np.ndarray,
    pace_diff: np.ndarray,
    tyre_diff: np.ndarray,
    laps_fresher: np.ndarray | None = None,
) -> np.ndarray:
    """The curve's probability for arrays of pairs."""
    drs = (
        (gap < curve.drs_gap_s)
        & (lap >= curve.drs_from_lap)
        & (since_neutral > curve.restart_laps)
    )
    logit = (
        curve.constant
        + curve.circuit
        + curve.gap * gap
        + curve.drs * drs
        + curve.pace_diff * np.clip(pace_diff, -curve.clip_s, curve.clip_s)
        + curve.tyre_diff * np.clip(tyre_diff, -curve.clip_s, curve.clip_s)
        + curve.close * np.maximum(0.0, curve.close_gap_s - gap)
    )
    if laps_fresher is not None:
        tens = np.clip(laps_fresher, -curve.age_clip, curve.age_clip) / 10.0
        logit = (
            logit + curve.fresher * np.maximum(0.0, tens) + curve.older * np.maximum(0.0, -tens)
        )
    # Cars far apart give huge values; beyond +-500 the probability is 0 or 1 either way.
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(logit, -500.0, 500.0))), dtype=np.float64)


def simulate(
    setup: RaceSetup,
    iterations: int = 1000,
    seed: int = 7,
    deterministic: bool = False,
    trace: bool = False,
    variants: Sequence[Mapping[str, tuple[Stint, ...]]] | None = None,
) -> SimulationResult:
    """Simulate the race ``iterations`` times.

    ``deterministic`` runs one iteration with every random element at its central
    value: no lap noise, no neutralisations or retirements, mean pit losses and
    priors, grid order after lap 1 and a pass whenever its probability exceeds 0.5.
    ``trace`` also returns every car's race time after each lap.

    ``variants`` lists alternative strategies, each for the same car or cars. Each is
    simulated ``iterations`` times with the same draws, in one go, and gives the same
    numbers as a call of its own with those strategies (mid-race setups; strategies of
    one length). The result then has ``iterations * len(variants)`` rows, one block each.
    """
    if deterministic:
        iterations = 1
    if variants is not None:
        if setup.state is None or deterministic:
            raise ValueError("variants need a random mid-race simulation")
        if len({len(s) for v in variants for s in v.values()}) != 1:
            raise ValueError("variants need strategies of one length")
        if len({frozenset(v) for v in variants}) != 1:
            raise ValueError("variants need the same cars")
        setup = setup.with_strategies(dict(variants[0]))
    if setup.state is not None:
        _check_state(setup)
    if setup.start_shift_s is not None:
        if setup.state is None:
            raise ValueError("a starting shift needs a mid-race state")
        if setup.start_shift_s.shape != (iterations, len(setup.cars)):
            raise ValueError("the starting shift needs a value per simulated race and car")
    copies = len(variants) if variants is not None else 1
    n_iter, n_cars, n_laps = iterations * copies, len(setup.cars), setup.laps
    rng: dict[str, Any] = _streams(seed)
    if copies > 1:
        rng = {name: _Repeated(stream, copies) for name, stream in rng.items()}
    compounds = sorted(
        {s.compound for c in setup.cars for s in c.strategy}
        | {s.compound for v in variants or () for plan in v.values() for s in plan}
        | set(setup.wear)
        | set(setup.tyre_table or {})
        | {c.neutral_rule.compound for c in setup.cars if c.neutral_rule is not None}
    )
    index = {c: i for i, c in enumerate(compounds)}
    offset = np.array([setup.compound_offset.get(c, 0.0) for c in compounds])
    max_stops = max(len(c.strategy) for c in setup.cars)
    policy_car = np.array([c.policy for c in setup.cars])
    reacting = np.array([c.reacts for c in setup.cars])
    if policy_car.any():
        if setup.stop_curve is None:
            raise ValueError("cars follow the stop policy but the setup has no stop curve")
        max_stops = max(max_stops, POLICY_STINTS)
    if setup.neutral_schedule is not None and len(setup.neutral_schedule) <= setup.laps:
        raise ValueError("the neutralisation schedule needs an entry per lap")
    # One block per variant: (variant, car, stint).
    plan_lap = np.full((copies, n_cars, max_stops + 1), 10_000, dtype=np.int64)
    plan_compound = np.zeros((copies, n_cars, max_stops + 1), dtype=np.int64)
    for k, setup_car in enumerate(setup.cars):
        for v in range(copies):
            varied = variants[v] if variants else {}
            strategy = varied.get(setup_car.driver_id, setup_car.strategy)
            for j, planned in enumerate(strategy):
                plan_lap[v, k, j] = planned.lap
                plan_compound[v, k, j] = index[planned.compound]
    plan_compound = np.repeat(plan_compound, iterations, axis=0)
    grid = np.array([c.grid for c in setup.cars], dtype=float)
    form_rank = np.array([c.form_rank for c in setup.cars], dtype=float)
    pace_mean = np.array([c.pace_pct for c in setup.cars])
    pace_sd = np.array([c.pace_sd_pct for c in setup.cars])

    # Draws, each from its own stream (common random numbers across setups).
    if setup.state is not None:
        start_pos = np.zeros((n_iter, n_cars), dtype=np.int64)  # not used mid-race
    elif deterministic:
        start_pos = np.argsort(np.argsort(grid))[None, :] + 1
    else:
        start_pos = setup.start.positions(grid, form_rank, rng["start"], n_iter)
    if deterministic:
        pace = pace_mean[None, :]
        wear = np.array([setup.wear.get(c, 0.05) for c in compounds])[None, :]
        pit_draw = np.full((1, n_cars, max_stops + 1), setup.pit_loss_s)
        noise = np.zeros((1, n_cars, n_laps + 1))
        hazard_u = np.ones((1, n_laps + 1))
        pass_u = np.full((1, n_cars, n_laps + 1), 0.5)
        retire_u = np.ones((1, n_cars, n_laps + 1))
    else:
        pace = pace_mean + pace_sd * rng["pace"].standard_normal((n_iter, n_cars))
        wear_mean = np.array([setup.wear.get(c, 0.05) for c in compounds])
        wear_sd = np.array([setup.wear_sd.get(c, 0.0) for c in compounds])
        wear = np.maximum(
            0.0, wear_mean + wear_sd * rng["wear"].standard_normal((n_iter, len(compounds)))
        )
        pit_draw = _split_normal(
            rng["pit"],
            (n_iter, n_cars, max_stops + 1),
            setup.pit_loss_s,
            setup.pit_low_s,
            setup.pit_high_s,
        )
        noise = setup.lap_noise_s * rng["noise"].standard_normal((n_iter, n_cars, n_laps + 1))
        hazard_u = rng["hazard"].random((n_iter, n_laps + 1))
        pass_u = rng["passing"].random((n_iter, n_cars, n_laps + 1))
        retire_u = rng["retire"].random((n_iter, n_cars, n_laps + 1))
    kind_u = rng["duration"].random((n_iter, n_laps + 1))
    duration_u = rng["duration"].random((n_iter, n_laps + 1))
    pit_draw = np.broadcast_to(pit_draw, (n_iter, n_cars, max_stops + 1))
    stop_rule = None
    if setup.stop_curve is not None and policy_car.any():
        stop_rule = _StopRule(setup, setup.stop_curve, compounds, policy_car, rng, n_iter)
    teammates = [
        (i, j)
        for i, a in enumerate(setup.cars)
        for j, b in enumerate(setup.cars[:i])
        if setup.double_stop_s > 0 and a.team is not None and a.team == b.team
    ]
    rules = [c.neutral_rule for c in setup.cars]
    has_rule = np.array([r is not None for r in rules])
    if has_rule.any():
        rule_first = np.array([r.first if r else 0 for r in rules])
        rule_last = np.array([r.last if r else -1 for r in rules])
        rule_compound = np.array([index[r.compound] if r else 0 for r in rules])
        rule_extra = np.array([bool(r and r.extra) for r in rules])
        rule_yields = np.array([bool(r and r.yields) for r in rules])
        rule_used = np.zeros((n_iter, n_cars), dtype=bool)
        rule_lap = np.full((n_iter, n_cars), -1, dtype=np.int64)
    names = [c.driver_id for c in setup.cars]
    orders = [
        (o, names.index(o.driver), names.index(o.let_by))
        for o in setup.team_orders
        if o.driver in names and o.let_by in names
    ]
    order_done = [np.zeros(n_iter, dtype=bool) for _ in orders]
    rows = np.arange(n_iter)[:, None]
    cars_idx = np.arange(n_cars)[None, :]
    known_retirement = np.array(
        [n_laps if c.retire_lap is None else c.retire_lap for c in setup.cars]
    )
    plan_laps = np.repeat(plan_lap, iterations, axis=0)
    if setup.stop_sd_laps > 0 and not deterministic:
        shift = np.rint(
            setup.stop_sd_laps * rng["strategy"].standard_normal((n_iter, n_cars, max_stops + 1))
        ).astype(np.int64)
        is_planned = plan_laps < 10_000
        moved = np.clip(plan_laps + shift, 2, n_laps - 1)
        moved[:, :, 0] = 0
        # Keep stops in order, at least one lap apart.
        for j in range(1, max_stops + 1):
            moved[:, :, j] = np.maximum(moved[:, :, j], moved[:, :, j - 1] + 1)
        plan_laps = np.where(is_planned, moved, plan_laps)

    sc_count = np.zeros(n_iter, dtype=np.int64)
    vsc_count = np.zeros(n_iter, dtype=np.int64)
    sc_d = np.asarray(setup.sc_durations or (3,), dtype=np.int64)
    vsc_d = np.asarray(setup.vsc_durations or (1,), dtype=np.int64)
    stint = np.zeros((n_iter, n_cars), dtype=np.int64)
    compound = plan_compound[:, :, 0].copy()
    if setup.state is None:
        # Lap 1.
        gaps = np.asarray(setup.lap1_gaps_s, dtype=float)
        gap_at = np.interp(
            start_pos - 1,
            np.arange(gaps.size),
            gaps,
            right=gaps[-1] + 0.6 * (start_pos.max() - gaps.size),
        )
        cum = setup.lap1_s + gap_at + (0.0 if deterministic else noise[:, :, 1])
        alive = np.ones((n_iter, n_cars), dtype=bool)
        if not deterministic:
            alive &= retire_u[:, :, 1] >= setup.start.retire_lap1
        laps_done = np.where(alive, 1, 0)
        age = np.ones((n_iter, n_cars))
        stops = np.zeros((n_iter, n_cars), dtype=np.int64)
        state = np.zeros(n_iter, dtype=np.int64)
        remaining = np.zeros(n_iter, dtype=np.int64)
        since = np.full(n_iter, 999, dtype=np.int64)
        first_lap = 2
    else:
        now = setup.state
        cum = np.broadcast_to(np.asarray(now.race_time_s, dtype=float), (n_iter, n_cars)).copy()
        if setup.start_shift_s is not None:
            cum += np.concatenate([setup.start_shift_s] * copies)
        alive = np.isfinite(cum)
        laps_done = np.where(alive, now.lap, 0)
        age = np.broadcast_to(np.asarray(now.tyre_age, dtype=float), (n_iter, n_cars)).copy()
        stops = np.broadcast_to(np.asarray(now.stops, dtype=np.int64), (n_iter, n_cars)).copy()
        state = np.full(n_iter, now.neutral if now.neutral_laps > 0 else GREEN, dtype=np.int64)
        remaining = np.full(n_iter, now.neutral_laps, dtype=np.int64)
        since = np.full(n_iter, now.laps_since_neutral, dtype=np.int64)
        first_lap = now.lap + 1
    cum = np.where(alive, cum, np.inf)
    by_lap = np.full((n_iter, n_cars, n_laps + 1), np.nan) if trace else None
    stops_trace = np.full((n_iter, n_cars, n_laps + 1), -1, dtype=np.int16) if trace else None
    age_trace = np.full((n_iter, n_cars, n_laps + 1), np.nan, dtype=np.float32) if trace else None
    compound_trace = np.full((n_iter, n_cars, n_laps + 1), -1, dtype=np.int8) if trace else None

    def keep_trace(lap: int) -> None:
        if by_lap is None or stops_trace is None or age_trace is None or compound_trace is None:
            return
        by_lap[:, :, lap] = cum
        stops_trace[:, :, lap] = stops
        age_trace[:, :, lap] = age
        compound_trace[:, :, lap] = compound

    keep_trace(first_lap - 1)
    if setup.tyre_table is not None:
        longest = max(len(v) for v in setup.tyre_table.values())
        table = np.zeros((len(compounds), longest))
        for c, values in setup.tyre_table.items():
            row = np.asarray(values, dtype=float)
            table[index[c], : row.size] = row
            table[index[c], row.size :] = row[-1]

        def tyre_term(compound: np.ndarray, age: np.ndarray) -> np.ndarray:
            return np.asarray(
                table[compound, np.clip(age.astype(np.int64), 0, longest - 1)], dtype=np.float64
            )
    else:

        def tyre_term(compound: np.ndarray, age: np.ndarray) -> np.ndarray:
            return np.asarray(
                offset[compound] + wear[rows, compound] * (age - setup.ref_age), dtype=np.float64
            )

    # Neutralisations deployed during the simulation; the one in progress at the start
    # is known when the strategies are chosen.
    fresh = np.zeros(n_iter, dtype=bool)
    previous = state.copy()
    out_now = setup.state is not None and setup.state.neutral_first
    closing = np.asarray(setup.sc_closing, dtype=float)
    sc_laps = np.full(n_iter, 0 if setup.state is None else setup.state.sc_laps, dtype=np.int64)

    def deployment(
        lap: int, neutral: np.ndarray, since: np.ndarray
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Deployments on a green ``lap``: whether, SC or VSC, laps neutralised after it."""
        hazard = np.where(since <= 2, setup.hazard_restart[lap], setup.hazard_green[lap])
        deploy = (neutral == GREEN) & (hazard_u[:, lap] < hazard)
        is_sc = kind_u[:, lap] < setup.sc_share[lap]
        sc_pick = np.minimum((duration_u[:, lap] * sc_d.size).astype(int), sc_d.size - 1)
        vsc_pick = np.minimum((duration_u[:, lap] * vsc_d.size).astype(int), vsc_d.size - 1)
        return deploy, is_sc, np.where(is_sc, sc_d[sc_pick], vsc_d[vsc_pick])

    if setup.state is None:
        # Lap 1 may deploy a safety car or VSC that neutralises the laps after it.
        deploy, is_sc, length = deployment(1, state, since)
        sc_count += deploy & is_sc
        vsc_count += deploy & ~is_sc
        start_new = deploy & (length > 0)
        state = np.where(start_new, np.where(is_sc, SC, VSC), state)
        remaining = np.where(start_new, length, remaining)

    # One block per lap: a lap's draws are then read from consecutive memory.
    noise_by_lap, pass_by_lap, retire_by_lap = (
        np.ascontiguousarray(np.moveaxis(draws, 2, 0)) for draws in (noise, pass_u, retire_u)
    )
    for lap in range(first_lap, n_laps + 1):
        # Neutralisation state for this lap (deployed on an earlier green lap).
        if setup.neutral_schedule is not None:
            state = np.full(n_iter, setup.neutral_schedule[lap], dtype=np.int64)
        neutral = state.copy()
        # This lap may deploy one that neutralises the following laps.
        deploy, is_sc, length = deployment(lap, neutral, since)
        if setup.neutral_schedule is not None:
            deploy = np.zeros(n_iter, dtype=bool)
        first_neutral = (neutral != GREEN) & (previous == GREEN)
        fresh = (fresh | first_neutral) & (neutral != GREEN)
        previous = neutral
        sc_count += deploy & is_sc
        vsc_count += deploy & ~is_sc

        # Pit stops on this in-lap (optionally brought forward under a neutralisation).
        next_lap = plan_laps[rows, cars_idx, stint + 1]
        pitting = (next_lap == lap) & alive
        if setup.sc_pit_window > 0:
            early = fresh[:, None] & (next_lap > lap) & (next_lap - lap <= setup.sc_pit_window)
            pitting |= early & alive & reacting
        if stop_rule is not None:
            # Rivals react to one that comes out on the first simulated lap, too.
            just_out = first_neutral | (neutral != GREEN) & (out_now and lap == first_lap)
            pitting |= alive & stop_rule.pits(
                lap, neutral, just_out, compound, age, stops, stint < max_stops - 1
            )
        rule_fires = None
        extra_stop = None
        if has_rule.any():
            window = has_rule & (rule_first <= lap) & (lap <= rule_last)
            rule_fires = fresh[:, None] & window[None, :] & alive & ~rule_used
            # Bring forward: only a planned stop can be brought forward.
            rule_fires &= rule_extra[None, :] | (next_lap < 10_000)
            rule_used |= rule_fires
            rule_fires &= ~(pitting & rule_yields[None, :])
            rule_lap = np.where(rule_fires, lap, rule_lap)
            extra_stop = rule_fires & rule_extra[None, :] & ~pitting
            pitting = pitting | rule_fires

        tyre_value = tyre_term(compound, age)
        clean = (
            setup.base_lap_s * (1.0 + pace / 100.0)
            + tyre_value
            + setup.fuel_s * (lap - setup.ref_lap)
            + noise_by_lap[lap]
        )
        neutral_lap = setup.base_lap_s * np.where(
            neutral == SC, setup.sc_lap_factor, setup.vsc_lap_factor
        )
        lap_time = np.where((neutral != GREEN)[:, None], neutral_lap[:, None], clean)
        # Indexed by stint (equal to stops made before the race; mid-race it
        # counts from the current stint, so plans need not repeat past stops).
        loss = pit_draw[rows, np.arange(n_cars)[None, :], stint]
        factor = np.where(
            neutral == GREEN,
            1.0,
            np.where(neutral == VSC, setup.neutral_pit_factor(VSC), setup.pit_neutral_factor),
        )
        loss = loss * factor[:, None]
        natural = cum + lap_time + np.where(pitting, loss, 0.0)
        if closing.size:
            left = closing[np.minimum(sc_laps, closing.size - 1)]
            # A safety car drawn here came out during the green lap before: that lap's
            # share still has to be applied. A known one starts on the lap it came out.
            drawn = (sc_laps == 0) & (setup.neutral_schedule is None)
            left = np.where(drawn, left * closing[min(1, closing.size - 1)], left)
            sc_laps = np.where(neutral == SC, sc_laps + 1 + drawn, 0)
            natural += np.where(
                (neutral == SC)[:, None], _closing_shift(cum, setup.sc_gap_s, left), 0.0
            )
        for i, j in teammates:
            # The car ahead at the start of the lap is served first.
            both = pitting[:, i] & pitting[:, j]
            i_first = cum[:, i] <= cum[:, j]
            mine, other = natural[:, i].copy(), natural[:, j].copy()
            natural[:, j] = np.where(
                both & i_first, np.maximum(other, mine + setup.double_stop_s), other
            )
            natural[:, i] = np.where(
                both & ~i_first, np.maximum(mine, other + setup.double_stop_s), mine
            )

        # Resolve the order (start-of-lap order, front to back).
        order = np.argsort(cum, axis=1)
        if stop_rule is not None:
            stop_rule.note_undercuts(order, cum, pitting)
        resolved = natural.copy()
        if n_cars > 1:
            # Everything in running order, one row per place.
            running_cars, stopping = _by_place(alive, order), _by_place(pitting, order)
            start, mine, tyre = (
                _by_place(cum, order),
                _by_place(natural, order),
                _by_place(tyre_value, order),
            )
            car_pace = _by_place(setup.base_lap_s * pace / 100.0, order)
            both = running_cars[1:] & running_cars[:-1]
            # Retired cars sit at infinity; their gap is meaningless and masked.
            gap = np.where(
                both, np.where(both, start[1:], 0.0) - np.where(both, start[:-1], 0.0), np.inf
            )
            no_pit = ~stopping[1:] & ~stopping[:-1]
            close = both & no_pit & (neutral == GREEN) & (gap <= setup.pass_curve.max_gap_s)
            curve, fresher = setup.pass_curve, None
            if curve.fresher or curve.older:
                ages = _by_place(age, order)
                fresher = ages[:-1] - ages[1:]
            p = pass_probability(
                curve,
                gap,
                lap,
                since,
                car_pace[1:] - car_pace[:-1],
                tyre[1:] - tyre[:-1],
                fresher,
            )
            passed = _by_place(pass_by_lap[lap], order)[1:] < p
            behind_sc = neutral == SC
            done = mine.copy()
            # The slowest car ahead on track: a car in the pit lane blocks nobody.
            slowest_ahead = np.where(stopping[0], -np.inf, mine[0])
            for k in range(1, n_cars):
                held = np.maximum(mine[k], slowest_ahead + setup.held_gap_s)
                through = np.minimum(mine[k], slowest_ahead - PASS_MARGIN_S)
                value = np.where(close[k - 1], np.where(passed[k - 1], through, held), mine[k])
                # Under a safety car nobody passes and the field closes up.
                value = np.where(
                    behind_sc, np.maximum(mine[k], slowest_ahead + setup.sc_gap_s), value
                )
                value = np.where(running_cars[k], value, np.inf)
                done[k] = value
                on_track = np.isfinite(value) & ~stopping[k]
                slowest_ahead = np.where(on_track, np.maximum(slowest_ahead, value), slowest_ahead)
            np.put_along_axis(resolved, order, done.T, axis=1)
            sc_rows = neutral == SC
            if sc_rows.any():
                # Full compression: leader's time plus a fixed gap per place.
                ranks = np.argsort(np.argsort(resolved, axis=1), axis=1)
                lead = resolved.min(axis=1, keepdims=True)
                squeezed = lead + ranks * setup.sc_gap_s
                if closing.size:  # never closer than the settled gap, but not closed up yet
                    squeezed = np.maximum(squeezed, resolved)
                resolved = np.where(sc_rows[:, None] & np.isfinite(resolved), squeezed, resolved)
            for (team_order, a, b), done_before in zip(orders, order_done, strict=True):
                if lap < team_order.lap:
                    continue
                ranks = np.argsort(np.argsort(resolved, axis=1), axis=1)
                with np.errstate(invalid="ignore"):  # retired cars sit at infinity
                    ahead = resolved[:, a] - resolved[:, b]
                swap = (
                    ~done_before
                    & (neutral == GREEN)
                    & np.isfinite(resolved[:, a])
                    & np.isfinite(resolved[:, b])
                    & (ranks[:, b] == ranks[:, a] - 1)
                    & (ahead <= team_order.within_s)
                )
                taken = resolved[:, b].copy()
                resolved[:, a] = np.where(swap, taken, resolved[:, a])
                resolved[:, b] = np.where(swap, taken + team_order.cost_s, resolved[:, b])
                done_before |= swap

        # Retirements, then advance tyres and stints.
        if not deterministic:
            retire = alive & (retire_by_lap[lap] < setup.retire_per_lap)
            alive &= ~retire
        alive &= lap <= known_retirement
        cum = np.where(alive, resolved, np.inf)
        laps_done = np.where(alive, lap, laps_done)
        stops += pitting
        advance = pitting if extra_stop is None else pitting & ~extra_stop
        stint = np.where(advance, stint + 1, stint)
        fitted = plan_compound[rows, cars_idx, stint]
        if stop_rule is not None:
            fitted = np.where(policy_car, stop_rule.fits(lap, compound, pitting), fitted)
        if rule_fires is not None:
            fitted = np.where(rule_fires, rule_compound[None, :], fitted)
        compound = np.where(pitting, fitted, compound)
        age = np.where(pitting, setup.new_set_age, age + 1.0)

        # Advance the neutralisation state.
        running = remaining > 0
        remaining = np.where(running, remaining - 1, remaining)
        ended = running & (remaining == 0)
        state = np.where(ended, GREEN, state)
        start_new = deploy & (length > 0)
        state = np.where(start_new, np.where(is_sc, SC, VSC), state)
        remaining = np.where(start_new, length, remaining)
        since = np.where(neutral != GREEN, 0, since + 1)
        keep_trace(lap)

    # Classification: finishers by time, then retirements by laps completed.
    key = np.where(np.isfinite(cum), cum, 1e12 - laps_done * 1e6)
    position = np.argsort(np.argsort(key, axis=1), axis=1) + 1
    return SimulationResult(
        drivers=tuple(c.driver_id for c in setup.cars),
        position=position.astype(np.int64),
        finish_time_s=cum,
        laps_completed=laps_done.astype(np.int64),
        stops=stops,
        sc_count=sc_count,
        vsc_count=vsc_count,
        seed=seed,
        deterministic=deterministic,
        race_time_by_lap=by_lap,
        stops_by_lap=stops_trace,
        tyre_age_by_lap=age_trace,
        compound_by_lap=compound_trace,
        compounds=tuple(compounds) if trace else (),
        rule_lap=rule_lap if has_rule.any() else None,
    )


class _Repeated:
    """A random stream whose draws repeat along the first axis, once per variant."""

    def __init__(self, stream: np.random.Generator, copies: int) -> None:
        self.stream = stream
        self.copies = copies

    def _repeat(self, draws: np.ndarray) -> np.ndarray:
        return np.concatenate([draws] * self.copies)

    def random(self, shape: tuple[int, ...]) -> np.ndarray:
        return self._repeat(self.stream.random((shape[0] // self.copies, *shape[1:])))

    def standard_normal(self, shape: tuple[int, ...]) -> np.ndarray:
        return self._repeat(self.stream.standard_normal((shape[0] // self.copies, *shape[1:])))


class _StopRule:
    """Stops of the cars that follow the stop policy, for every iteration at once."""

    def __init__(
        self,
        setup: RaceSetup,
        curve: StopCurve,
        compounds: list[str],
        policy_car: np.ndarray,
        rng: dict[str, Any],
        n_iter: int,
    ) -> None:
        self.curve = curve
        n_cars = len(setup.cars)
        self.total = curve.logit.shape[-1] - 1
        if setup.laps > self.total:
            raise ValueError("the stop curve is for a shorter race")
        self.cars = policy_car[None, :]
        # Engine compound index -> curve index, and back.
        unknown = [c for c in compounds if c not in curve.compounds]
        if unknown or any(c not in compounds for c in curve.compounds):
            raise ValueError("the stop curve and the setup use different compounds")
        self.to_curve = np.array([curve.compounds.index(c) for c in compounds])
        self.to_engine = np.array([compounds.index(c) for c in curve.compounds])
        self.need = np.broadcast_to(
            np.array([0 if c.second_compound else 1 for c in setup.cars]), (n_iter, n_cars)
        ).copy()
        self.covered = np.zeros((n_iter, n_cars), dtype=bool)
        shape = (n_iter, n_cars, setup.laps + 1)
        self.stop_u = rng["policy"].random(shape)
        self.fit_u = rng["fitting"].random(shape)
        self.choices = np.cumsum(curve.next_compound, axis=-1)

    def pits(
        self,
        lap: int,
        neutral: np.ndarray,
        first_neutral: np.ndarray,
        compound: np.ndarray,
        age: np.ndarray,
        stops: np.ndarray,
        room: np.ndarray,
    ) -> np.ndarray:
        """Which policy cars stop at the end of ``lap``."""
        status = np.where(neutral == GREEN, 0, neutral + 2 * first_neutral)
        oldest = self.curve.logit.shape[4] - 1
        logit = self.curve.logit[
            status[:, None],
            self.to_curve[compound],
            self.need,
            np.minimum(stops, 2),
            np.minimum(age, oldest).astype(np.int64),
            lap,
        ]
        p = 1.0 / (1.0 + np.exp(-(logit + self.curve.covered * self.covered)))
        # No stop on the lap after one; the two-compound rule is met by the flag.
        stop = (self.stop_u[:, :, lap] < p) & (age >= 2)
        stop |= (self.need == 1) & (lap >= self.total - 2)
        return np.asarray(stop & self.cars & room & (lap < self.total), dtype=bool)

    def note_undercuts(self, order: np.ndarray, cum: np.ndarray, pitting: np.ndarray) -> None:
        """Remember who was just undercut by the car directly behind."""
        time = np.take_along_axis(cum, order, axis=1)
        pits = np.take_along_axis(pitting, order, axis=1)
        running = np.isfinite(time)
        gap = np.where(running[:, 1:], time[:, 1:], 1e9) - np.where(
            running[:, :-1], time[:, :-1], 0.0
        )
        flag = np.zeros_like(pits)
        flag[:, :-1] = pits[:, 1:] & ~pits[:, :-1] & (gap < self.curve.cover_gap_s)
        np.put_along_axis(self.covered, order, flag, axis=1)

    def fits(self, lap: int, compound: np.ndarray, pitting: np.ndarray) -> np.ndarray:
        """The compound each policy car fits, and whether it now has used two."""
        left = 1.0 - lap / self.total
        middle, late = self.curve.phase_shares
        phase = 2 if left < late else 1 if left < middle else 0
        current = self.to_curve[compound]
        edges = self.choices[current, self.need, phase]
        pick = np.minimum((self.fit_u[:, :, lap][:, :, None] >= edges).sum(axis=-1), 2)
        self.need = np.where(pitting & self.cars & (pick != current), 0, self.need)
        return np.asarray(self.to_engine[pick], dtype=np.int64)


def _check_state(setup: RaceSetup) -> None:
    """Reject a mid-race state that does not fit the setup."""
    now = setup.state
    if now is None:  # pragma: no cover - callers check
        return
    n = len(setup.cars)
    if not (len(now.race_time_s) == len(now.tyre_age) == len(now.stops) == n):
        raise ValueError("the race state needs one entry per car")
    if not 1 <= now.lap < setup.laps:
        raise ValueError(f"state lap {now.lap} is outside 1..{setup.laps - 1}")
    for car in setup.cars:
        if any(stint.lap <= now.lap for stint in car.strategy[1:]):
            raise ValueError(f"{car.driver_id}: planned stops must come after lap {now.lap}")


def summarise(result: SimulationResult) -> list[dict[str, float | str]]:
    """Per car: mean and median position, 10-90 % interval, win/podium/top-10/DNF chance."""
    rows: list[dict[str, float | str]] = []
    pos = result.position
    finished = np.isfinite(result.finish_time_s)
    for k, driver in enumerate(result.drivers):
        p = pos[:, k]
        rows.append(
            {
                "driver_id": driver,
                "mean_position": float(np.mean(p)),
                "median_position": float(np.median(p)),
                "p10": float(np.quantile(p, 0.1)),
                "p90": float(np.quantile(p, 0.9)),
                "win": float(np.mean(p == 1)),
                "podium": float(np.mean(p <= 3)),
                "top10": float(np.mean(p <= 10)),
                "dnf": float(np.mean(~finished[:, k])),
                "mean_stops": float(np.mean(result.stops[:, k])),
            }
        )
    return sorted(rows, key=lambda r: float(r["mean_position"]))


def stints(plan: Sequence[tuple[int, str]]) -> tuple[Stint, ...]:
    """``[(0, "medium"), (24, "hard")]`` as stints."""
    return tuple(Stint(int(lap), str(c)) for lap, c in plan)


__all__ = [
    "CarSetup",
    "NeutralRule",
    "RaceSetup",
    "RaceState",
    "SimulationResult",
    "Stint",
    "TeamOrder",
    "pass_probability",
    "simulate",
    "stints",
    "summarise",
]
