"""Corrections of the stop policy's chances and its own terms for first neutralised laps."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.stop_policy import (
    CORRECTIONS,
    NO_CORRECTION,
    STATUSES,
    StopPolicy,
    fit_correction,
)

LAPS = 50


def _rows(events: int = 12, seed: int = 3) -> pl.DataFrame:
    """Cars that mostly stop near lap 20; every fourth car waits until lap 35."""
    rng = np.random.default_rng(seed)
    rows = []
    for e in range(events):
        for car in range(8):
            stop = (35 if car % 4 == 0 else 20) + int(rng.integers(-3, 4))
            for lap in range(2, stop + 1):
                first = lap == 10 + e
                rows.append(
                    {
                        "event_id": f"2024-{e + 1:02d}",
                        "season": 2024,
                        "lap": lap,
                        "total_laps": LAPS,
                        "compound": "medium",
                        "age": float(lap),
                        "stops": 0,
                        "need": True,
                        "status": "sc_first" if first else "green",
                        "covered": False,
                        "pits": lap == stop,
                        "next_compound": "hard",
                    }
                )
    return pl.DataFrame(rows)


ROWS = _rows()


@pytest.mark.parametrize("version", CORRECTIONS)
@pytest.mark.parametrize("first", [False, True])
def test_the_simulators_tables_agree_with_the_prediction(version: str, first: bool) -> None:
    policy = StopPolicy(first=first).fit(ROWS).correct(ROWS, version)
    part = ROWS.head(60)
    table = policy.curve(LAPS).logit
    z = [
        table[STATUSES.index(r["status"]), 1, 1, 0, int(r["age"]), r["lap"]]
        for r in part.iter_rows(named=True)
    ]
    assert policy.predict(part) == pytest.approx(1 / (1 + np.exp(-np.array(z))), abs=1e-9)


def test_passed_hazards_add_up_lap_by_lap() -> None:
    policy = StopPolicy().fit(ROWS)
    car = ROWS.filter(pl.col("status") == "green").head(1)
    path = pl.concat([car.with_columns(lap=pl.lit(x), age=pl.lit(float(x))) for x in (1, 2, 3)])
    p = policy.predict(path)
    assert policy.passed(path) == pytest.approx(
        [0.0, -np.log(1 - p[0]), -np.log((1 - p[0]) * (1 - p[1]))]
    )


def test_a_car_that_waited_gets_a_lower_chance() -> None:
    plain = StopPolicy().fit(ROWS)
    patient = plain.correct(ROWS, "patient")
    _, b, c = patient.correction
    assert b == 1.0
    assert c > 0
    late = ROWS.filter((pl.col("lap") == 30) & (pl.col("status") == "green")).head(1)
    assert patient.predict(late)[0] < plain.predict(late)[0]


def test_an_overconfident_chance_is_pulled_back() -> None:
    rng = np.random.default_rng(1)
    z = rng.normal(0, 1, 20000)
    pits = (rng.random(z.size) < 1 / (1 + np.exp(-z))).astype(float)
    a, b, c = fit_correction(2 * z, np.zeros(z.size), pits, slope=True, wait=False)
    assert (a, b, c) == pytest.approx((0.0, 0.5, 0.0), abs=0.05)


def test_stored_policies_come_back_and_old_ones_still_load() -> None:
    policy = StopPolicy(first=True).fit(ROWS).correct(ROWS, "both")
    again = StopPolicy.from_dict(policy.to_dict())
    assert again.predict(ROWS) == pytest.approx(policy.predict(ROWS))
    old = StopPolicy().fit(ROWS).to_dict()
    assert "correction" not in old, "an unchanged policy is stored as before"
    assert StopPolicy.from_dict(old).correction == NO_CORRECTION
    with pytest.raises(ValueError, match="unknown correction"):
        policy.correct(ROWS, "louder")


def _with_gaps(rows: pl.DataFrame) -> pl.DataFrame:
    """Every third car sits 0.5 s behind another and stops half as often."""
    rng = np.random.default_rng(5)
    close = pl.Series(rng.random(rows.height) < 0.3)
    pits = rows["pits"].to_numpy() & ~(close.to_numpy() & (rng.random(rows.height) < 0.5))
    return rows.with_columns(
        gap_ahead_s=pl.when(close).then(0.5).otherwise(None), pits=pl.Series(pits)
    )


@pytest.mark.parametrize("gap", ["green", "all"])
def test_cars_close_behind_another_get_a_lower_chance(gap: str) -> None:
    rows = _with_gaps(ROWS)
    policy = StopPolicy(gap=gap).fit(rows)
    assert policy.close_effect(0.5, 0) < 0
    assert policy.close_effect(None, 0) == 0.0
    assert policy.close_effect(5.0, 0) == 0.0
    assert (policy.close_effect(0.5, STATUSES.index("sc")) == 0.0) == (gap == "green")
    again = StopPolicy.from_dict(policy.to_dict())
    assert again.predict(rows) == pytest.approx(policy.predict(rows))


def test_the_forecast_adds_the_gap_like_the_model() -> None:
    from apex.models.stop_forecast import NeutralRates, StopForecaster, situations

    rows = _with_gaps(ROWS)
    policy = StopPolicy(gap="all").fit(rows)
    green = rows.filter(pl.col("status") == "green").head(40)
    calm = NeutralRates(sc=1e-9, vsc=1e-9, sc_stays=0.5, vsc_stays=0.5)
    forecaster = StopForecaster(policy, calm)
    first = [forecaster.hazard(car)[0] for car in situations(green)]
    assert first == pytest.approx(policy.predict(green), rel=1e-6)
    with pytest.raises(ValueError, match="unknown gap"):
        StopPolicy(gap="near")
