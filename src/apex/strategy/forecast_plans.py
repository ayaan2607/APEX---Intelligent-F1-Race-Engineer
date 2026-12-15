"""Every car's likely next stop, as a plan for the pit windows (an experiment).

**Not used for live windows:** it was better on 2023-2024 but not on 2025 (decision C6).
The backtest can still run it.

The next stop is placed on its median lap, with the most likely tyre, in place of the
circuit's usual plan. Only one stop is planned, because a pit window looks a few laps
ahead. A window asks what happens once the rival has stopped, so the median is that of
the stop *if it comes*, however likely that is.
"""

from __future__ import annotations

import polars as pl

from apex.models.stop_forecast import CarSituation, StopForecaster, offset_so_far
from apex.simulation.engine import Stint
from apex.simulation.snapshot import RaceSnapshot


def forecast_plans(
    snapshot: RaceSnapshot, rows: pl.DataFrame, forecaster: StopForecaster
) -> dict[str, tuple[Stint, ...]]:
    """The current stint and the forecast next stop of every running car.

    Args:
        snapshot: The race at the end of a lap, under green.
        rows: Feature rows of the race; only completed laps are used.
        forecaster: Stop policy and neutralisation rates.

    Returns:
        Plan per driver; the current stint alone when no lap is left for a stop.
    """
    lap, total = snapshot.lap, snapshot.total_laps
    offset = offset_so_far(forecaster.policy, rows, lap, total)
    plans = {}
    for car in snapshot.cars:
        situation = CarSituation(
            lap=lap,
            total_laps=total,
            compound=car.compound,
            age=car.tyre_age,
            stops=car.stops,
            need=not car.compound_rule_met,
        )
        forecast = forecaster.forecast(situation, offset)
        stop = forecast.quantile(0.5)
        stints = [Stint(0, car.compound)]
        if stop is not None:
            stints.append(Stint(stop, max(forecast.tyre, key=lambda c: forecast.tyre[c])))
        plans[car.driver_id] = tuple(stints)
    return plans


__all__ = ["forecast_plans"]
