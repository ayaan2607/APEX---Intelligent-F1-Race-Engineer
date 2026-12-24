"""M04 dynamic pit windows: undercut and overcut against nearby rivals (decision W5).

The evaluator works on a mid-race :class:`~apex.simulation.engine.RaceSetup`
(from :func:`apex.simulation.snapshot.mid_race_setup`). It changes the stop laps
of two cars, the *focus* car and a *rival*, simulates the next laps with common
random numbers (every scenario draws the same noise, pit losses, safety cars and
passing chances) and reads the race times lap by lap.

* **Scenario** (:meth:`PitWindowEvaluator.scenario`): the focus car stops on lap
  ``f`` and the rival on lap ``r`` (or not at all). Outcome: P(focus ahead at the
  end of lap ``max(f, r) + 1``), the change of the focus car's advantage over the
  rival by then, and P(the focus car rejoins within
  :attr:`WindowConfig.traffic_gap_s` behind a car that is slower on the next lap).
* **Undercut** against a car ahead: the focus car stops on each of the next
  :attr:`WindowConfig.candidate_laps` laps before the rival's planned stop. The
  rival either *covers* (stops the next lap) or *stays* on its plan (at least two
  laps later); the two outcomes
  are weighted by the rival-response model.
  With a :class:`~apex.models.window_calibration.WindowCalibration` the weighted
  probability is corrected for the gap (decision W8); the raw value is kept.
* **Overcut** against a car ahead: the rival stops on its planned lap (the next
  lap when its plan has no stop in the next laps) and the focus car stays out
  and stops on each later lap.

A *window* is the set of laps where P(gain the place) reaches
:attr:`WindowConfig.threshold`: its earliest, strongest (highest probability)
and latest laps. Windows are for green-flag running: safety-car opportunities
belong to M05.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import polars as pl

from apex.models.response import ResponseModel
from apex.models.window_calibration import WindowCalibration
from apex.simulation.engine import RaceSetup, SimulationResult, Stint, simulate

NEVER = 10_000
"""Plan lap of a stop that never happens (pads strategies to a common length)."""
UNDERCUT, OVERCUT = "undercut", "overcut"


@dataclass(frozen=True)
class WindowConfig:
    """Settings of the pit-window evaluation."""

    candidate_laps: int = 8
    iterations: int = 500
    seed: int = 7
    threshold: float = 0.5
    max_gap_s: float = 5.0
    traffic_gap_s: float = 1.5


@dataclass(frozen=True)
class ScenarioOutcome:
    """One scenario's outcome (see the module docstring)."""

    focus_lap: int
    rival_lap: int | None
    measured_lap: int
    p_ahead: float
    gain_s: float
    traffic_risk: float
    iterations: int


@dataclass(frozen=True)
class LapOption:
    """Stopping the focus car on :attr:`lap`.

    Attributes:
        p_gain: P(the focus car ends ahead of the rival), response-weighted for
            an undercut, and corrected when the evaluator has a calibration.
        p_gain_raw: The same before the correction (equal without one, and for
            an overcut).
        p_cover: P(ahead) when the rival covers (undercut only).
        p_stay: P(ahead) when the rival stays on its plan (the rival's planned
            stop for an overcut).
        response_probability: P(the rival covers), from the response model.
        response_risk: Loss of P(gain) caused by a cover, weighted by its chance.
            Like ``p_cover`` and ``p_stay`` it is a raw simulated value.
        expected_gain_s: Expected change of the focus car's advantage (s).
        traffic_risk: P(rejoining within the traffic gap behind a slower car).
    """

    lap: int
    p_gain: float
    p_gain_raw: float
    p_cover: float | None
    p_stay: float
    response_probability: float | None
    response_risk: float | None
    expected_gain_s: float
    traffic_risk: float


@dataclass(frozen=True)
class PitWindow:
    """An undercut or overcut window against one rival."""

    kind: str
    focus: str
    rival: str
    lap: int
    gap_s: float
    earliest: int | None
    strongest: int | None
    latest: int | None
    options: tuple[LapOption, ...]
    rival_plan_lap: int | None
    notes: tuple[str, ...] = field(default=())

    @property
    def best(self) -> LapOption | None:
        """The option at the strongest lap."""
        return next((o for o in self.options if o.lap == self.strongest), None)


def _next_stop(strategy: Sequence[Stint], after: int) -> Stint | None:
    return next((s for s in strategy[1:] if after < s.lap < NEVER), None)


def _other_compound(compound: str) -> str:
    return "medium" if compound == "hard" else "hard"


def with_stop(
    strategy: Sequence[Stint], lap: int | None, compound: str | None, now: int
) -> tuple[Stint, ...]:
    """The strategy with its next stop (after ``now``) moved to ``lap``.

    ``lap`` None removes the next stop. ``compound`` defaults to the planned
    compound of the next stop, or another dry compound when none is planned.
    Later planned stops stay, at least one lap after the moved one.
    """
    current = strategy[0]
    planned = [s for s in strategy[1:] if now < s.lap < NEVER]
    nxt = planned[0] if planned else None
    rest = planned[1:]
    out = [current]
    if lap is not None:
        new = compound or (nxt.compound if nxt else _other_compound(current.compound))
        out.append(Stint(lap, new))
    for stint in rest:
        out.append(Stint(max(stint.lap, out[-1].lap + 1), stint.compound))
    return tuple(out)


def _pad(strategy: tuple[Stint, ...], length: int) -> tuple[Stint, ...]:
    """Pad with never-taken stops so every scenario draws the same pit losses."""
    pad = [Stint(NEVER + i, strategy[-1].compound) for i in range(length - len(strategy))]
    return strategy + tuple(pad)


class PitWindowEvaluator:
    """Pit-window evaluation on one mid-race setup (see the module docstring).

    Args:
        setup: A mid-race setup (with ``state``).
        response: Rival-response model (``None``: every rival stays on its plan).
        config: Evaluation settings.
    """

    def __init__(
        self,
        setup: RaceSetup,
        response: ResponseModel | None = None,
        config: WindowConfig | None = None,
        calibration: WindowCalibration | None = None,
    ) -> None:
        """Keep the setup with fixed stop laps (no stop-lap jitter)."""
        if setup.state is None:
            raise ValueError("the pit-window evaluator needs a mid-race setup")
        self.setup = replace(setup, stop_sd_laps=0.0)
        self.state = setup.state
        self.response = response
        self.calibration = calibration
        self.config = config or WindowConfig()
        self.total_laps = setup.laps
        self.drivers = [c.driver_id for c in setup.cars]

    # Scenarios -------------------------------------------------------------

    def index(self, driver_id: str) -> int:
        """Position of ``driver_id`` in the setup."""
        return self.drivers.index(driver_id)

    def plan(self, driver_id: str) -> tuple[Stint, ...]:
        """The car's plan in the setup."""
        return self.setup.cars[self.index(driver_id)].strategy

    def run(
        self, strategies: dict[str, tuple[Stint, ...]], laps: int, length: int
    ) -> SimulationResult:
        """Simulate to lap ``laps`` with some strategies replaced (padded to ``length``)."""
        padded = {d: _pad(s, length) for d, s in strategies.items()}
        setup = replace(self.setup.with_strategies(padded), laps=laps)
        return simulate(setup, self.config.iterations, self.config.seed, trace=True)

    def scenario(
        self,
        focus: str,
        rival: str,
        focus_plan: tuple[Stint, ...],
        rival_plan: tuple[Stint, ...],
        measure_lap: int,
        laps: int | None = None,
        length: int | None = None,
    ) -> ScenarioOutcome:
        """P(focus ahead of rival at the end of ``measure_lap``) and the gain.

        ``laps`` (simulated distance) and ``length`` (strategy length) default to
        the minimum needed; pass common values to compare scenarios with common
        random numbers.
        """
        measure = min(measure_lap, self.total_laps)
        laps = min(max(laps or measure, measure), self.total_laps)
        size = max(len(s.strategy) for s in self.setup.cars)
        length = max(length or 0, len(focus_plan), len(rival_plan), size)
        result = self.run({focus: focus_plan, rival: rival_plan}, laps, length)
        f, r = self.index(focus), self.index(rival)
        trace = result.race_time_by_lap
        assert trace is not None
        t_f, t_r = trace[:, f, measure], trace[:, r, measure]
        valid = np.isfinite(t_f) & np.isfinite(t_r)
        start = self.state.race_time_s[r] - self.state.race_time_s[f]
        p = float(np.mean(t_f[valid] < t_r[valid])) if valid.any() else float("nan")
        gain = float(np.mean(t_r[valid] - t_f[valid]) - start) if valid.any() else float("nan")
        stop = _next_stop(focus_plan, self.state.lap)
        traffic = (
            self.traffic(trace, f, stop.lap, focus_plan) if stop and stop.lap <= laps else 0.0
        )
        rival_stop = _next_stop(rival_plan, self.state.lap)
        return ScenarioOutcome(
            focus_lap=stop.lap if stop else NEVER,
            rival_lap=rival_stop.lap if rival_stop else None,
            measured_lap=measure,
            p_ahead=p,
            gain_s=gain,
            traffic_risk=traffic,
            iterations=int(valid.sum()),
        )

    def _tyres(self, car: int, lap: int, plan: Sequence[Stint] | None = None) -> tuple[str, float]:
        """Compound and age of a car on ``lap`` if it follows its plan."""
        strategy = plan or self.setup.cars[car].strategy
        compound, age = strategy[0].compound, self.state.tyre_age[car] + (lap - self.state.lap - 1)
        for stint in strategy[1:]:
            if self.state.lap < stint.lap < lap:
                compound = stint.compound
                age = self.setup.new_set_age + (lap - stint.lap - 1)
        return compound, age

    def _clean_lap(self, car: int, lap: int, plan: Sequence[Stint] | None = None) -> float:
        compound, age = self._tyres(car, lap, plan)
        table = self.setup.tyre_table or {}
        values = table.get(compound)
        if values:
            tyre = values[int(np.clip(age, 0, len(values) - 1))]
        else:
            tyre = self.setup.compound_offset.get(compound, 0.0) + self.setup.wear.get(
                compound, 0.05
            ) * (age - self.setup.ref_age)
        return self.setup.base_lap_s * (1 + self.setup.cars[car].pace_pct / 100.0) + tyre

    def traffic(self, trace: np.ndarray, car: int, in_lap: int, plan: Sequence[Stint]) -> float:
        """P(rejoining within the traffic gap behind a car slower on the out-lap)."""
        times = trace[:, :, in_lap]
        mine = times[:, car]
        ahead = np.where(times < mine[:, None], times, -np.inf)
        ahead[:, car] = -np.inf
        nearest = np.argmax(ahead, axis=1)
        gap = mine - ahead[np.arange(times.shape[0]), nearest]
        my_lap = self._clean_lap(car, in_lap + 1, plan)
        slower = np.array(
            [self._clean_lap(int(j), in_lap + 1) > my_lap for j in range(times.shape[1])]
        )
        risky = np.isfinite(gap) & (gap < self.config.traffic_gap_s) & slower[nearest]
        valid = np.isfinite(mine)
        return float(np.mean(risky[valid])) if valid.any() else 0.0

    # Windows ---------------------------------------------------------------

    def rivals(self, focus: str) -> list[str]:
        """Cars ahead of ``focus`` within :attr:`WindowConfig.max_gap_s`."""
        times = self.state.race_time_s
        mine = times[self.index(focus)]
        out = [
            (mine - t, d)
            for d, t in zip(self.drivers, times, strict=True)
            if d != focus and np.isfinite(t) and 0 < mine - t <= self.config.max_gap_s
        ]
        return [d for _, d in sorted(out)]

    def candidates(self) -> list[int]:
        """The next laps on which the focus car could stop."""
        first = self.state.lap + 1
        last = min(self.state.lap + self.config.candidate_laps, self.total_laps - 2)
        return list(range(first, last + 1))

    def response_probability(self, focus: str, rival: str, lap: int) -> float | None:
        """P(the rival covers when the focus car stops on ``lap``)."""
        if self.response is None:
            return None
        f, r = self.index(focus), self.index(rival)
        ahead = lap - self.state.lap - 1
        row = pl.DataFrame(
            {
                "gap_s": [float(self.state.race_time_s[f] - self.state.race_time_s[r])],
                "defender_age": [float(self.state.tyre_age[r] + ahead)],
                "attacker_age": [float(self.state.tyre_age[f] + ahead)],
                "laps_left_fraction": [(self.total_laps - lap) / self.total_laps],
                "defender_compound": [self.plan(rival)[0].compound],
                "defender_stops": [int(self.state.stops[r])],
            }
        )
        return float(self.response.predict(row)[0])

    def _window(
        self,
        kind: str,
        focus: str,
        rival: str,
        options: list[LapOption],
        rival_lap: int | None,
        notes: list[str],
    ) -> PitWindow:
        good = [o for o in options if o.p_gain >= self.config.threshold]
        f, r = self.index(focus), self.index(rival)
        return PitWindow(
            kind=kind,
            focus=focus,
            rival=rival,
            lap=self.state.lap,
            gap_s=float(self.state.race_time_s[f] - self.state.race_time_s[r]),
            earliest=min(o.lap for o in good) if good else None,
            strongest=max(good, key=lambda o: (o.p_gain, o.p_gain_raw, o.expected_gain_s)).lap
            if good
            else None,
            latest=max(o.lap for o in good) if good else None,
            options=tuple(options),
            rival_plan_lap=rival_lap,
            notes=tuple(notes),
        )

    def _length(self, *plans: tuple[Stint, ...]) -> int:
        """Common strategy length: room for one added stop in any scenario."""
        return 2 + max(*(len(p) for p in plans), *(len(c.strategy) for c in self.setup.cars))

    def undercut_option(
        self,
        focus: str,
        rival: str,
        lap: int,
        compound: str | None = None,
        horizon: int | None = None,
        length: int | None = None,
    ) -> LapOption:
        """The focus car stops on ``lap``; the rival covers or stays on its plan."""
        now = self.state.lap
        focus_plan, rival_plan = self.plan(focus), self.plan(rival)
        planned = _next_stop(rival_plan, now)
        f_plan = with_stop(focus_plan, lap, compound, now)
        length = length or self._length(focus_plan, rival_plan)
        stay_lap = self._stay_lap(planned, lap)
        stay = with_stop(rival_plan, stay_lap, None, now)
        measure = stay_lap + 1 if stay_lap else min(lap + 3, self.total_laps)
        stay_out = self.scenario(focus, rival, f_plan, stay, measure, horizon, length)
        covered = None
        if lap + 1 < self.total_laps:
            cover = with_stop(rival_plan, lap + 1, None, now)
            covered = self.scenario(focus, rival, f_plan, cover, lap + 2, horizon, length)
        q = self.response_probability(focus, rival, lap)
        weight = 0.0 if q is None or covered is None else q
        p_cover = covered.p_ahead if covered is not None else None
        cover_gain = covered.gain_s if covered is not None else 0.0
        raw = weight * (p_cover or 0.0) + (1 - weight) * stay_out.p_ahead
        return LapOption(
            lap=lap,
            p_gain=self._corrected(raw, focus, rival),
            p_gain_raw=raw,
            p_cover=p_cover,
            p_stay=stay_out.p_ahead,
            response_probability=q,
            response_risk=None
            if q is None or p_cover is None
            else q * max(0.0, stay_out.p_ahead - p_cover),
            expected_gain_s=weight * cover_gain + (1 - weight) * stay_out.gain_s,
            traffic_risk=stay_out.traffic_risk,
        )

    def _corrected(self, p: float, focus: str, rival: str) -> float:
        """An undercut probability corrected for the current gap (decision W8)."""
        if self.calibration is None:
            return p
        f, r = self.index(focus), self.index(rival)
        gap = float(self.state.race_time_s[f] - self.state.race_time_s[r])
        return float(self.calibration.apply(np.array([p]), np.array([gap]))[0])

    def _stay_lap(self, planned: Stint | None, lap: int) -> int | None:
        """The rival's stop when it does not cover (None: no stop before the flag).

        Its planned stop, at least two laps after the focus car's.
        """
        stay = max(planned.lap, lap + 2) if planned else None
        return stay if stay is not None and stay < self.total_laps else None

    def undercut(self, focus: str, rival: str, compound: str | None = None) -> PitWindow:
        """The undercut window against ``rival`` (a car ahead)."""
        now = self.state.lap
        focus_plan, rival_plan = self.plan(focus), self.plan(rival)
        planned = _next_stop(rival_plan, now)
        # Stopping on or after the rival's planned lap is an overcut, not an undercut.
        laps = [lap for lap in self.candidates() if planned is None or lap < planned.lap]
        notes = [] if planned else [f"{rival} has no planned stop: 'stays' means no stop"]
        # One distance for every scenario keeps the random draws common.
        stay_ends = []
        for lap in laps:
            stay_lap = self._stay_lap(planned, lap)
            stay_ends.append(stay_lap + 1 if stay_lap else lap + 3)
        horizon = min(max(stay_ends, default=now + 2), self.total_laps)
        length = self._length(focus_plan, rival_plan)
        options = [
            self.undercut_option(focus, rival, lap, compound, horizon, length) for lap in laps
        ]
        return self._window(
            UNDERCUT, focus, rival, options, planned.lap if planned else None, notes
        )

    def overcut(self, focus: str, rival: str, compound: str | None = None) -> PitWindow:
        """The overcut window against ``rival``: it stops first, the focus car stays out."""
        now = self.state.lap
        focus_plan, rival_plan = self.plan(focus), self.plan(rival)
        planned = _next_stop(rival_plan, now)
        notes: list[str] = []
        if self.calibration is not None:
            notes.append("overcut probabilities are not corrected: no labelled overcuts")
        last = self.state.lap + self.config.candidate_laps
        if planned is not None and planned.lap < last:
            rival_lap = planned.lap
        else:
            rival_lap = now + 1
            notes.append(
                f"{rival} has no planned stop in the next laps: assumed on lap {rival_lap}"
            )
        r_plan = with_stop(rival_plan, rival_lap, None, now)
        laps = [lap for lap in self.candidates() if lap > rival_lap]
        horizon = min(max(laps, default=rival_lap) + 1, self.total_laps)
        length = self._length(focus_plan, rival_plan)
        options = []
        for lap in laps:
            out = self.scenario(
                focus,
                rival,
                with_stop(focus_plan, lap, compound, now),
                r_plan,
                lap + 1,
                horizon,
                length,
            )
            options.append(
                LapOption(
                    lap=lap,
                    p_gain=out.p_ahead,
                    p_gain_raw=out.p_ahead,
                    p_cover=None,
                    p_stay=out.p_ahead,
                    response_probability=None,
                    response_risk=None,
                    expected_gain_s=out.gain_s,
                    traffic_risk=out.traffic_risk,
                )
            )
        return self._window(OVERCUT, focus, rival, options, rival_lap, notes)

    def windows(self, focus: str) -> list[PitWindow]:
        """Undercut and overcut windows against every rival ahead within range."""
        out = []
        for rival in self.rivals(focus):
            out.append(self.undercut(focus, rival))
            out.append(self.overcut(focus, rival))
        return out


__all__ = [
    "OVERCUT",
    "UNDERCUT",
    "LapOption",
    "PitWindow",
    "PitWindowEvaluator",
    "ScenarioOutcome",
    "WindowConfig",
    "with_stop",
]
