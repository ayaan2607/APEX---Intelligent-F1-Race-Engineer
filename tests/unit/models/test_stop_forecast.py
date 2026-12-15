"""Rolling the stop policy forward and learning from the race so far."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import polars as pl
import pytest

from apex.models.stop_forecast import (
    CarSituation,
    NeutralRates,
    StopForecaster,
    offset_so_far,
    race_curve,
    race_offset,
)
from apex.models.stop_policy import STATUSES, StopPolicy, stop_rows
from tests.unit.models.test_stop_policy import LAPS, features

QUIET = NeutralRates(sc=0.0, vsc=0.0, sc_stays=0.5, vsc_stays=0.5)
CAR = CarSituation(lap=10, total_laps=LAPS, compound="medium", age=11, stops=0, need=True)


def _rate(green: float = 0.1, sc_first: float = 0.8) -> StopPolicy:
    policy = StopPolicy("rate").fit(stop_rows(features()))
    policy.rates = [green, 0.0001, 0.0001, sc_first, 0.0001]
    return policy


def test_a_constant_chance_gives_a_geometric_first_stop() -> None:
    found = StopForecaster(_rate(0.1), QUIET).forecast(CAR)
    assert found.laps == tuple(range(11, LAPS))
    for horizon in (1, 3, 5, 10):
        assert found.within(horizon) == pytest.approx(1 - 0.9**horizon)
    assert found.any_stop == pytest.approx(1 - 0.9 ** len(found.laps))
    laps = [found.quantile(q) or 0 for q in (0.1, 0.5, 0.9)]
    assert 10 < laps[0] < laps[1] < laps[2]
    assert sum(found.tyre.values()) == pytest.approx(1.0)


def test_a_possible_safety_car_raises_the_chance() -> None:
    quiet = StopForecaster(_rate(), QUIET).forecast(CAR).within(1)
    rates = replace(QUIET, sc=0.1)
    assert StopForecaster(_rate(), rates).forecast(CAR).within(1) == pytest.approx(
        0.9 * quiet + 0.1 * 0.8
    )


def test_a_safety_car_in_progress_is_not_a_new_deployment() -> None:
    forecaster = StopForecaster(_rate(), QUIET)
    under = forecaster.hazard(replace(CAR, status="sc"))
    assert under[0] == pytest.approx(0.0001, rel=0.01)
    # It ends with chance 1/2 per lap: the chance returns to the green value.
    assert under[1] == pytest.approx(0.5 * 0.1 + 0.5 * 0.0001, rel=0.01)
    assert under[-1] == pytest.approx(0.1, rel=0.01)


def test_no_lap_left_means_no_stop() -> None:
    found = StopForecaster(_rate(), QUIET).forecast(replace(CAR, lap=LAPS - 1))
    assert (found.laps, found.any_stop, found.quantile(0.5), found.tyre) == ((), 0.0, None, {})


def test_neutral_rates_are_counted_per_lap() -> None:
    rates = NeutralRates.fit(stop_rows(features(races=10)))
    assert rates.vsc < rates.sc < 0.1
    assert 0.5 < rates.sc_stays < 0.9  # three laps each in the synthetic races


def test_the_race_so_far_moves_the_forecast() -> None:
    rows = stop_rows(features())
    policy = StopPolicy().fit(rows)
    race = rows.filter(pl.col("session_id") == rows["session_id"][0])
    none = race.with_columns(pits=pl.lit(False))
    green = none.filter((pl.col("status") == "green") & (pl.col("lap") <= 20))
    expected = policy.predict(green).sum()
    assert race_offset(policy, none, 20) == pytest.approx(np.log(10 / (expected + 10)))
    assert race_offset(policy, race, 1) == 0.0
    forecaster = StopForecaster(policy, QUIET)
    assert forecaster.forecast(CAR, -0.5).within(5) < forecaster.forecast(CAR).within(5)


def test_only_completed_laps_are_used() -> None:
    frame = features(races=1)
    policy = StopPolicy().fit(stop_rows(features()))
    changed = frame.with_columns(
        label_is_pit_in_lap=pl.when(pl.col("lap") >= 15)
        .then(pl.lit(True))
        .otherwise(pl.col("label_is_pit_in_lap"))
    )
    before = offset_so_far(policy, frame, 15, LAPS)
    assert before == offset_so_far(policy, changed, 15, LAPS)
    assert before == offset_so_far(policy, frame.filter(pl.col("lap") <= 16), 15, LAPS)
    assert before != 0.0
    curve = race_curve(policy, frame, 15, LAPS)
    np.testing.assert_allclose(curve.logit - policy.curve(LAPS).logit, before)
    assert curve.logit.shape[0] == len(STATUSES)
