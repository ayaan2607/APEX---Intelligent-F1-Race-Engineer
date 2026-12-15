"""Forecast next stops as plans for the pit windows."""

from __future__ import annotations

from apex.models.stop_forecast import NeutralRates, StopForecaster
from apex.models.stop_policy import StopPolicy, stop_rows
from apex.simulation.snapshot import snapshot_from_features
from apex.strategy.forecast_plans import forecast_plans
from tests.unit.intelligence.test_competitors import _race
from tests.unit.models.test_stop_policy import LAPS, features

FORECASTER = StopForecaster(
    StopPolicy().fit(stop_rows(features())), NeutralRates(0.01, 0.01, 0.7, 0.5)
)


def test_every_car_gets_its_forecast_stop() -> None:
    rows = _race()
    snapshot = snapshot_from_features(rows, 12, LAPS)
    plans = forecast_plans(snapshot, rows, FORECASTER)
    assert set(plans) == {c.driver_id for c in snapshot.cars}
    for car in snapshot.cars:
        now, stop = plans[car.driver_id]
        assert (now.lap, now.compound) == (0, car.compound)
        assert 12 < stop.lap < LAPS
        if not car.compound_rule_met:
            assert stop.compound != car.compound


def test_plans_do_not_use_later_laps() -> None:
    rows = _race()
    snapshot = snapshot_from_features(rows, 12, LAPS)
    early = rows.filter(rows["lap"] <= 13)
    assert forecast_plans(snapshot, early, FORECASTER) == forecast_plans(
        snapshot, rows, FORECASTER
    )


def test_no_stop_is_planned_when_no_lap_is_left() -> None:
    rows = _race()
    snapshot = snapshot_from_features(rows, LAPS - 1, LAPS)
    plans = forecast_plans(snapshot, rows, FORECASTER)
    assert all(len(plan) == 1 for plan in plans.values())
