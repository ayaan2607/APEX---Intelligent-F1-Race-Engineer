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


__all__ = ["DegradationModel", "StintForecast", "StintQuery"]
