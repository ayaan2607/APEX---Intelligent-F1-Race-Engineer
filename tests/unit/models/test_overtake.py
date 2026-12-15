"""Overtaking pairs and model."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.overtake import OvertakeModel, battle_pairs, subgroup_metrics, tyre_frame
from apex.models.pace_data import prepare_pace_laps
from apex.models.protocols import PassQuery
from tests.unit.models import synthetic


def _features(swap_laps: tuple[int, ...] = (10,)) -> pl.DataFrame:
    """Synthetic race rows with close cars; drivers 2 and 3 swap at the given laps."""
    frame = synthetic.features(races=3, noise=0.05)
    swapped = pl.lit(False)
    for lap in swap_laps:
        swapped = swapped | (pl.col("lap") > lap)
    order = (
        pl.when(swapped & (pl.col("driver_id") == "driver_2"))
        .then(4)
        .when(swapped & (pl.col("driver_id") == "driver_3"))
        .then(3)
        .otherwise(pl.col("order_at_line"))
    )
    return frame.with_columns(
        order_at_line=order,
        interval_to_ahead_at_line_ms=pl.when(pl.col("order_at_line") == 1)
        .then(None)
        .otherwise(800),
        laps_down_at_line=pl.lit(0),
    )


def test_pairs_take_the_outcome_from_the_next_line() -> None:
    features = _features(swap_laps=(10,))
    laps = prepare_pace_laps(features.lazy()).laps
    pairs = battle_pairs(tyre_frame(laps, laps), features)
    race = pairs.filter(pl.col("session_id") == "2024-01-R")
    passes = race.filter(pl.col("passed"))
    assert passes.select("lap", "driver_id", "ahead_id").rows() == [(10, "driver_3", "driver_2")]
    assert race.filter(pl.col("lap") == 11).filter(pl.col("driver_id") == "driver_2").height == 1
    assert (race["gap"] == 0.8).all()


def test_lapped_and_distant_cars_are_not_pairs() -> None:
    features = _features(swap_laps=())
    features = features.with_columns(
        laps_down_at_line=pl.when(pl.col("driver_id") == "driver_3").then(1).otherwise(0),
        interval_to_ahead_at_line_ms=pl.when(pl.col("driver_id") == "driver_2")
        .then(4000)
        .otherwise(pl.col("interval_to_ahead_at_line_ms")),
    )
    laps = prepare_pace_laps(features.lazy()).laps
    pairs = battle_pairs(tyre_frame(laps, laps), features)
    assert set(pairs["driver_id"]) == {"driver_1"}


def test_pair_inputs_use_only_earlier_laps() -> None:
    features = _features()
    laps = prepare_pace_laps(features.lazy()).laps
    train = laps.filter(pl.col("session_id") != "2024-01-R")
    test = laps.filter(pl.col("session_id") == "2024-01-R")
    before = battle_pairs(tyre_frame(test, train), features).filter(pl.col("lap") == 20)
    changed = test.with_columns(
        y=pl.when(pl.col("lap") >= 20).then(pl.col("y") + 5.0).otherwise(pl.col("y"))
    )
    after = battle_pairs(tyre_frame(changed, train), features).filter(pl.col("lap") == 20)
    inputs = ["driver_id", "gap", "drs", "pace_diff", "tyre_diff", "pace_missing"]
    assert before.select(inputs).equals(after.select(inputs))


def _simulated_pairs(n: int = 30000, seed: int = 0) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    gap = rng.uniform(0.1, 3.0, n)
    pace = rng.normal(0, 0.6, n)
    tyre = rng.normal(0, 0.4, n)
    drs = gap < 1.0
    eta = -3.0 - 1.0 * gap + 1.0 * drs - 1.5 * pace - 1.5 * tyre
    passed = rng.random(n) < 1 / (1 + np.exp(-eta))
    return pl.DataFrame(
        {
            "circuit_id": np.where(rng.random(n) < 0.5, "alpha", "beta"),
            "gap": gap,
            "drs": drs,
            "pace_diff": pace,
            "tyre_diff": tyre,
            "pace_missing": np.zeros(n, dtype=bool),
            "passed": passed,
        }
    )


def test_logistic_learns_gap_and_pace_and_beats_circuit_rate() -> None:
    pairs = _simulated_pairs()
    model = OvertakeModel(kind="logistic", close=False)
    model.fit(pairs)
    coef = dict(zip(model.terms, model.coef, strict=True))
    assert coef["gap"] < 0
    assert coef["pace_diff"] < 0
    assert coef["tyre_diff"] < 0
    baseline = OvertakeModel(kind="circuit")
    baseline.fit(pairs)
    assert baseline.terms == ("constant",)
    test = _simulated_pairs(seed=1)
    good = subgroup_metrics(test, model.predict(test))["all"]
    flat = subgroup_metrics(test, baseline.predict(test))["all"]
    assert good["log_loss"] < flat["log_loss"]
    assert good["roc_auc"] > 0.75


def test_pass_probability_matches_predict_and_round_trips() -> None:
    pairs = _simulated_pairs()
    model = OvertakeModel(kind="logistic")
    model.fit(pairs)
    close_fast = model.pass_probability(
        PassQuery("alpha", lap=20, gap_s=0.4, pace_diff_s=-0.8, tyre_diff_s=-0.3)
    )
    far_slow = model.pass_probability(
        PassQuery("alpha", lap=20, gap_s=2.5, pace_diff_s=0.5, tyre_diff_s=0.2)
    )
    restart = model.pass_probability(
        PassQuery("alpha", lap=20, gap_s=0.4, laps_since_neutral=1, pace_diff_s=-0.8)
    )
    assert close_fast > far_slow
    assert restart != close_fast  # no DRS in the first laps after a restart
    again = OvertakeModel.from_dict(model.to_dict())
    assert again.pass_probability(
        PassQuery("beta", lap=5, gap_s=1.2, pace_diff_s=None)
    ) == pytest.approx(model.pass_probability(PassQuery("beta", lap=5, gap_s=1.2)))
    with pytest.raises(ValueError, match="unknown overtaking model"):
        OvertakeModel(kind="forest")
