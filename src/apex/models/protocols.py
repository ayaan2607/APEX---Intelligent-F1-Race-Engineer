"""Model interfaces the simulator and intelligence modules depend on.

Implementations live beside them in :mod:`apex.models`; callers depend only on these
Protocols, so a model can be replaced without touching simulation or strategy.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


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


__all__ = [
    "DegradationModel",
    "PaceAdvantage",
    "PaceForecast",
    "PaceModel",
    "PaceQuery",
    "PastLap",
    "StintForecast",
    "StintQuery",
]
