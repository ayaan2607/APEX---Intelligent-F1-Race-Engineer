"""Model interfaces the simulator and intelligence modules depend on.

Implementations live beside them in :mod:`apex.models`; callers depend only on these
Protocols, so a model can be replaced without touching simulation or strategy.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np


@dataclass(frozen=True, slots=True)
class StintQuery:
    """The state of a car on tyres, and how far ahead to forecast.

    Attributes:
        circuit_id: Circuit (an unseen circuit falls back to season-wide terms).
        compound: ``soft``, ``medium`` or ``hard``.
        lap: The race lap the state refers to (the reference lap).
        tyre_age_laps: Tyre age at the start of that lap.
        stint_lap: Laps already completed in the stint (out-lap counts).
        track_temp_c: Track temperature, held for the forecast.
        laps_ahead: Number of future laps to forecast.
        traffic_1s: The car ahead is within 1 s (held for the forecast).
        traffic_2s: The car ahead is 1-2 s ahead.
        traffic_3s: The car ahead is 2-3 s ahead.
    """

    circuit_id: str
    compound: str
    lap: int
    tyre_age_laps: float
    stint_lap: int
    track_temp_c: float
    laps_ahead: int
    traffic_1s: bool = False
    traffic_2s: bool = False
    traffic_3s: bool = False


@dataclass(frozen=True, slots=True)
class StintForecast:
    """Expected lap-time change on the current tyres, with prediction intervals.

    Attributes:
        laps_ahead: 1..n.
        mean_delta_s: Expected lap time minus the reference lap's, per future lap
            (fuel burn, track evolution and tyre wear together).
        intervals: ``{level: (low, high)}`` bounds of the same deltas.
        circuit_known: Whether circuit-specific terms were available.
    """

    laps_ahead: tuple[int, ...]
    mean_delta_s: tuple[float, ...]
    intervals: dict[float, tuple[tuple[float, ...], tuple[float, ...]]]
    circuit_known: bool


@dataclass(frozen=True, slots=True, eq=False)
class StopCurve:
    """Stop policy of one race, as tables the simulator looks up.

    Attributes:
        logit: Log-odds of pitting on a lap, indexed ``[status, compound, need,
            stops, age, lap]``. Status: green, safety car, VSC, first lap of a safety
            car, first lap of a VSC; need: 1 while the two-compound rule is open;
            stops: 0, 1, 2 or more.
        covered: Added when the car directly behind pitted on the lap before.
        cover_gap_s: Largest gap behind for that.
        compounds: Compound order of the tables.
        next_compound: P(compound fitted), ``[current, need, phase, next]``.
        phase_shares: Shares of the race left below which the phase is middle, late.
    """

    logit: np.ndarray
    covered: float
    cover_gap_s: float
    compounds: tuple[str, ...]
    next_compound: np.ndarray
    phase_shares: tuple[float, float]


class DegradationModel(Protocol):
    """M01 tyre model as seen by its users."""

    name: str
    version: int | None

    def stint_forecast(self, query: StintQuery) -> StintForecast:
        """Forecast the lap-time change over the next laps of a stint."""
        ...

    def tyre_delta(
        self,
        circuit_id: str,
        compound: str,
        ages: Sequence[float],
        reference_age: float,
        track_temp_c: float,
    ) -> tuple[float, ...]:
        """Lap-time change from tyre age alone (fuel and track held fixed), seconds."""
        ...


@dataclass(frozen=True, slots=True)
class PastLap:
    """One earlier clean lap of a car in the race (green throughout, not a pit lap).

    Attributes:
        lap: Race lap number.
        compound: ``soft``, ``medium`` or ``hard``.
        tyre_age_laps: Tyre age at the start of the lap.
        stint_number: Stint the lap belongs to.
        stint_lap: Laps already completed in the stint (out-lap counts).
        track_temp_c: Track temperature known at the start of the lap.
        lap_time_s: The lap's time.
        traffic_1s: The car ahead was within 1 s at the start of the lap.
        traffic_2s: The car ahead was 1-2 s ahead.
        traffic_3s: The car ahead was 2-3 s ahead.
    """

    lap: int
    compound: str
    tyre_age_laps: float
    stint_number: int
    stint_lap: int
    track_temp_c: float
    lap_time_s: float
    traffic_1s: bool = False
    traffic_2s: bool = False
    traffic_3s: bool = False


@dataclass(frozen=True, slots=True)
class PaceQuery:
    """A car at the end of a lap: the next lap to predict and the clean laps so far.

    Attributes:
        circuit_id: Circuit.
        lap: The lap to predict.
        compound: Compound fitted for that lap.
        tyre_age_laps: Tyre age at its start.
        stint_number: Its stint.
        stint_lap: Laps already completed in the stint.
        track_temp_c: Latest track temperature.
        last_lap_green: Whether the previous lap ran entirely under green (None if
            unknown).
        history: The car's earlier clean laps in the race, oldest first.
        traffic_1s: The car ahead is within 1 s now.
        traffic_2s: The car ahead is 1-2 s ahead.
        traffic_3s: The car ahead is 2-3 s ahead.
    """

    circuit_id: str
    lap: int
    compound: str
    tyre_age_laps: float
    stint_number: int
    stint_lap: int
    track_temp_c: float
    last_lap_green: bool | None
    history: tuple[PastLap, ...]
    traffic_1s: bool = False
    traffic_2s: bool = False
    traffic_3s: bool = False


@dataclass(frozen=True, slots=True)
class PaceForecast:
    """Predictive distribution of a lap time, assuming the lap runs under green.

    Attributes:
        median_s: Point prediction (s).
        quantiles: ``{level: lap time}`` for levels 0.025 to 0.975.
        history_laps: Earlier clean laps the prediction used.
    """

    median_s: float
    quantiles: dict[float, float]
    history_laps: int

    def interval(self, level: float) -> tuple[float, float]:
        """Central interval at ``level`` (0.8 or 0.95)."""
        tail = round((1.0 - level) / 2.0, 6)
        return self.quantiles[tail], self.quantiles[round(1.0 - tail, 6)]


@dataclass(frozen=True, slots=True)
class PaceAdvantage:
    """Tyre- and fuel-corrected pace of car A minus car B (negative: A is faster).

    Attributes:
        mean_s: Expected difference per lap over the next laps (s).
        intervals: ``{level: (low, high)}``.
        laps_a: History laps of car A used.
        laps_b: History laps of car B used.
    """

    mean_s: float
    intervals: dict[float, tuple[float, float]]
    laps_a: int
    laps_b: int


class PaceModel(Protocol):
    """M02 pace model as seen by its users."""

    name: str
    version: int | None

    def next_lap(self, query: PaceQuery) -> PaceForecast:
        """Predict the next lap time from the car's laps so far."""
        ...

    def pace_advantage(
        self, circuit_id: str, history_a: Sequence[PastLap], history_b: Sequence[PastLap]
    ) -> PaceAdvantage | None:
        """Compare two cars' corrected pace; None without history for either."""
        ...


@dataclass(frozen=True, slots=True)
class PitLossEstimate:
    """Race time lost by one pit stop (in-lap plus out-lap against racing laps).

    Attributes:
        mean_s: Expected loss.
        intervals: Central intervals by level, e.g. ``{0.8: (low, high)}``.
        circuit_known: False when the circuit was not in the training data and the
            global value was used.
    """

    mean_s: float
    intervals: dict[float, tuple[float, float]]
    circuit_known: bool


class PitLossPredictor(Protocol):
    """Pit-loss model as seen by the simulator."""

    def pit_loss(
        self, circuit_id: str, neutralised: bool, kind: str | None = None
    ) -> PitLossEstimate:
        """Loss of a stop under green or under a safety car / virtual safety car.

        ``kind`` (``safety_car`` or ``vsc``) may be ignored by models that do not tell
        the two apart.
        """
        ...


@dataclass(frozen=True, slots=True)
class HazardQuery:
    """A race lap about to start under green.

    Attributes:
        circuit_id: Circuit.
        lap: Lap about to start (1 = the start).
        total_laps: Scheduled race distance.
        rain: Rain at the circuit now.
        laps_since_neutral: Laps since the last lap that started neutralised (a
            large number when there has been none).
    """

    circuit_id: str
    lap: int
    total_laps: int
    rain: bool = False
    laps_since_neutral: int = 999


@dataclass(frozen=True, slots=True)
class DeploymentProbability:
    """Probability of a deployment on one lap: any, safety car, virtual safety car."""

    any: float
    safety_car: float
    virtual_safety_car: float


class SafetyCarPredictor(Protocol):
    """Safety-car hazard as seen by the simulator."""

    def deployment(self, query: HazardQuery) -> DeploymentProbability:
        """Probability that an SC or VSC is deployed on the lap."""
        ...


@dataclass(frozen=True, slots=True)
class PassQuery:
    """A car within 3 s of the car ahead (same lap) as a lap starts.

    Attributes:
        circuit_id: Circuit.
        lap: Lap about to start.
        gap_s: Gap to the car ahead at the line.
        laps_since_neutral: As in :class:`HazardQuery` (DRS needs more than 2).
        pace_diff_s: Corrected-pace difference (car minus car ahead) over recent
            clean laps; None when either car has none.
        tyre_diff_s: Tyre model value difference for the lap (car minus car ahead).
        laps_fresher: Tyre age of the car ahead minus that of the car, in laps; None when
            either is unknown. Used only by a model fitted with it (Milestone 38).
    """

    circuit_id: str
    lap: int
    gap_s: float
    laps_since_neutral: int = 999
    pace_diff_s: float | None = None
    tyre_diff_s: float = 0.0
    laps_fresher: float | None = None


@dataclass(frozen=True, slots=True)
class PassCurve:
    """Logistic pass probability in closed form, for vectorised use.

    ``logit = constant + circuit + gap·g + drs·[g < drs_gap] + pace_diff·Δpace
    + tyre_diff·Δtyre + close·max(0, close_gap - g)``; Δpace and Δtyre are the
    follower minus the car ahead (s, clipped to ±``clip_s``). DRS needs lap
    ``drs_from_lap`` or later and more than ``restart_laps`` laps since a
    neutralisation. With ``fresher`` or ``older`` (Milestone 38) the logit also gains
    ``fresher·max(0, d) + older·max(0, -d)``, where ``d`` is by how many laps the tyres are
    fresher than those of the car ahead, clipped to ±``age_clip`` laps, in tens of laps.
    """

    constant: float
    circuit: float
    gap: float
    drs: float
    pace_diff: float
    tyre_diff: float
    close: float
    drs_gap_s: float
    close_gap_s: float
    clip_s: float
    drs_from_lap: int
    restart_laps: int
    max_gap_s: float
    fresher: float = 0.0
    older: float = 0.0
    age_clip: float = 30.0


class OvertakePredictor(Protocol):
    """Overtaking model as seen by the simulator."""

    def pass_probability(self, query: PassQuery) -> float:
        """Probability that the car is ahead of the car in front when the lap ends."""
        ...


@dataclass(frozen=True, slots=True)
class WeatherQuery:
    """The circuit weather station now and ten minutes ago.

    Attributes:
        circuit_id: Circuit.
        track_temp_c / air_temp_c / humidity_pct: Current values.
        raining: Rain now.
        rained_last_10min: Rain at some point in the last ten minutes.
        temp_change_10min: Track temperature now minus ten minutes ago.
        pressure_change_10min: Pressure now minus ten minutes ago (mbar).
    """

    circuit_id: str
    track_temp_c: float
    air_temp_c: float
    humidity_pct: float
    raining: bool = False
    rained_last_10min: bool = False
    temp_change_10min: float = 0.0
    pressure_change_10min: float = 0.0


@dataclass(frozen=True, slots=True)
class WeatherForecast:
    """Forecast for one horizon: median track temperature, intervals, rain chance."""

    horizon_min: int
    track_temp_c: float
    track_temp_intervals: dict[float, tuple[float, float]]
    rain_probability: float


class WeatherPredictor(Protocol):
    """Weather model as seen by the simulator."""

    def forecast(self, query: WeatherQuery, horizon_min: int) -> WeatherForecast:
        """Forecast at a horizon the model was trained for."""
        ...


@dataclass(frozen=True, slots=True)
class Interval:
    """A point estimate with central 80 % and 95 % intervals."""

    estimate: float
    low_80: float
    high_80: float
    low_95: float
    high_95: float


@dataclass(frozen=True, slots=True)
class DriverPaceInputs:
    """What a driver's race-pace prior was built from (percent; None when missing)."""

    driver_id: str
    form: float | None
    quali: float | None
    longrun: float | None
    longrun_laps: int


@dataclass(frozen=True, slots=True)
class DriverPacePrior:
    """Expected race pace relative to the field median, percent of a lap.

    Negative is faster. A prior, not a forecast of the result: fuel loads and
    engine modes in practice are unobserved, and the interval carries that.
    """

    driver_id: str
    pace_pct: Interval
    inputs: DriverPaceInputs


@dataclass(frozen=True, slots=True)
class CompoundPrior:
    """Expected race wear (s/lap of tyre age) and offset to the medium (s)."""

    compound: str
    wear: Interval
    offset_s: float
    practice_wear: float | None
    practice_laps: int


@dataclass(frozen=True, slots=True)
class WeekendPriors:
    """Race-day priors for one weekend, from sessions before the race only."""

    event_id: str
    circuit_id: str
    drivers: tuple[DriverPacePrior, ...]
    compounds: tuple[CompoundPrior, ...]


class PracticePriorPredictor(Protocol):
    """Practice intelligence (M03) as seen by the simulator."""

    def weekend_priors(
        self,
        event_id: str,
        circuit_id: str,
        drivers: Sequence[DriverPaceInputs],
        practice_wear: Mapping[str, tuple[float, int]],
    ) -> WeekendPriors:
        """Priors from each driver's inputs and practice wear per compound."""
        ...


class StartPredictor(Protocol):
    """Start model as seen by the simulator."""

    retire_lap1: float

    def positions(
        self, grid: np.ndarray, form_rank: np.ndarray, rng: np.random.Generator, draws: int
    ) -> np.ndarray:
        """Positions after lap 1 (1-based), shape ``(draws, cars)``."""
        ...


__all__ = [
    "CompoundPrior",
    "DegradationModel",
    "DeploymentProbability",
    "DriverPaceInputs",
    "DriverPacePrior",
    "HazardQuery",
    "Interval",
    "OvertakePredictor",
    "PaceAdvantage",
    "PaceForecast",
    "PaceModel",
    "PaceQuery",
    "PassCurve",
    "PassQuery",
    "PastLap",
    "PitLossEstimate",
    "PitLossPredictor",
    "PracticePriorPredictor",
    "SafetyCarPredictor",
    "StartPredictor",
    "StintForecast",
    "StintQuery",
    "StopCurve",
    "WeatherForecast",
    "WeatherPredictor",
    "WeatherQuery",
    "WeekendPriors",
]
