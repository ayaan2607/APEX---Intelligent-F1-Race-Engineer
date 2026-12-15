"""Tyre model (M01): data preparation, forecasting without leakage, fitting, intervals."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models.protocols import StintQuery
from apex.models.tyre import LinearModel, model_from_spec
from apex.models.tyre_data import forecast_task, prepare_laps
from apex.models.tyre_training import TyreConfig, TyreModel, choose, predictions_equal, train_final
from apex.models.validation import (
    BUCKETS,
    HorizonIntervals,
    cross_validate,
    forecast,
    grouped_folds,
    horizon_bucket,
    metrics,
)
from tests.unit.models import synthetic


def _laps(**kwargs: Any) -> pl.DataFrame:
    return prepare_laps(synthetic.features(**kwargs).lazy()).laps


def test_prepare_keeps_clean_dry_race_laps_and_counts_the_rest() -> None:
    frame = synthetic.features(races=2)
    wet = synthetic.features(races=1, season=2023).with_columns(
        compound=pl.lit("intermediate"), label_compound=pl.lit("intermediate")
    )
    unknown_gap = (
        frame.head(1)
        .with_columns(
            session_id=pl.lit("2024-09-R"),
            driver_id=pl.lit("x"),
            unknown=pl.lit([], pl.List(pl.String)),
        )
        .with_columns(interval_to_ahead_at_line_ms=pl.lit(None, pl.Int64))
    )
    prepared = prepare_laps(pl.concat([frame, wet, unknown_gap]).lazy())

    laps = prepared.laps
    assert prepared.excluded["wet_session_laps"] == wet.height
    # Pit-in and out-laps are not clean: one of each per driver.
    assert prepared.excluded["not_clean"] == 2 * 4 * 2
    assert prepared.excluded["unknown_condition"] == 1
    assert laps.height == frame.height - 2 * 4 * 2
    # The leader has no car ahead: not in traffic, not unknown.
    leader = laps.filter(pl.col("driver_id") == "driver_0")
    assert not leader["traffic_1s"].any()
    assert not leader["traffic_3s"].any()


def test_forecast_task_splits_stints_and_holds_conditions_at_the_origin() -> None:
    laps = _laps(races=1).with_columns(
        track_temp_c=pl.col("lap").cast(pl.Float64), traffic_1s=pl.col("lap") % 2 == 0
    )
    task = forecast_task(laps, anchor_laps=3)
    stint = "2024-01-R/driver_1/1"
    anchors = task.anchors.filter(pl.col("stint") == stint)
    targets = task.targets.filter(pl.col("stint") == stint)
    assert anchors["lap"].to_list() == [2, 3, 4]
    assert targets["lap"].min() == 5
    assert targets["horizon"].to_list() == [lap - 4 for lap in targets["lap"].to_list()]
    # Track temperature and traffic are those of the last anchor lap (lap 4).
    assert set(targets["track_temp_c"]) == {4.0}
    assert set(targets["traffic_1s"]) == {True}


def test_forecasts_do_not_depend_on_the_forecast_laps_times() -> None:
    laps = _laps(races=3, noise=0.2)
    model = model_from_spec({"model": "circuit_linear", "ridge": 1e3})
    model.fit(laps)
    task = forecast_task(laps, 3)
    before = forecast(model, task)
    later = type(task)(
        anchors=task.anchors, targets=task.targets.with_columns(y=pl.col("y") + 50.0)
    )
    after = forecast(model, later)
    assert after["pred"].to_list() == before["pred"].to_list()
    assert after["error"].to_list() == pytest.approx([e + 50.0 for e in before["error"]])


def test_future_laps_do_not_change_the_task_inputs() -> None:
    laps = _laps(races=1)
    task = forecast_task(laps, 3)
    late = laps.with_columns(
        track_temp_c=pl.when(pl.col("lap") > 30).then(55.0).otherwise(pl.col("track_temp_c")),
        y=pl.when(pl.col("lap") > 30).then(pl.col("y") + 9.0).otherwise(pl.col("y")),
    )
    other = forecast_task(late, 3)
    assert other.anchors.equals(task.anchors)
    assert other.targets.drop("y").equals(task.targets.drop("y"))


def test_linear_model_recovers_fuel_and_wear() -> None:
    laps = _laps(races=6)
    model = model_from_spec({"model": "global_linear"})
    assert isinstance(model, LinearModel)
    model.fit(laps)
    assert model.coefficient("fuel_track") == pytest.approx(synthetic.FUEL, abs=1e-3)
    for compound, wear in synthetic.WEAR.items():
        assert model.coefficient(f"wear_{compound}") == pytest.approx(wear, abs=1e-3)


def test_huber_weighting_resists_a_slow_lap() -> None:
    laps = _laps(races=6, noise=0.05)
    spoiled = laps.with_columns(
        y=pl.when((pl.col("driver_id") == "driver_1") & (pl.col("lap") == 30))
        .then(pl.col("y") + 60.0)
        .otherwise(pl.col("y"))
    )
    robust = LinearModel(circuit_terms=False, extra_terms=False, curvature=False, huber_delta=0.5)
    plain = LinearModel(circuit_terms=False, extra_terms=False, curvature=False, huber_delta=None)
    robust.fit(spoiled)
    plain.fit(spoiled)
    assert abs(robust.coefficient("wear_hard") - 0.03) < abs(plain.coefficient("wear_hard") - 0.03)
    assert robust.coefficient("wear_hard") == pytest.approx(0.03, abs=0.01)


def test_circuit_terms_fall_back_to_global_terms_for_an_unseen_circuit() -> None:
    laps = _laps(races=6)
    model = model_from_spec({"model": "circuit_linear", "ridge": 1e3})
    model.fit(laps)
    unseen = laps.head(5).with_columns(circuit_id=pl.lit("nowhere"))
    assert np.isfinite(model.relative(unseen)).all()


def test_grouped_folds_are_deterministic_disjoint_and_complete() -> None:
    keys = [f"2024-{i:02d}-R" for i in range(1, 11)] * 3
    folds = grouped_folds(keys, 4)
    assert folds == grouped_folds(list(reversed(keys)), 4)
    flat = [k for fold in folds for k in fold]
    assert sorted(flat) == sorted(set(keys))
    assert len(flat) == len(set(flat))
    with pytest.raises(ValueError, match="folds"):
        grouped_folds(keys, 11)


def test_cross_validation_never_scores_a_race_the_model_was_fitted_on() -> None:
    laps = _laps(races=6, noise=0.1)
    seen: list[set[str]] = []

    class Spy(LinearModel):
        def fit(self, laps: pl.DataFrame) -> None:
            seen.append(set(laps["session_id"].unique()))
            super().fit(laps)

    def factory() -> Spy:
        return Spy(circuit_terms=False, extra_terms=False, curvature=False, huber_delta=None)

    scored = cross_validate(factory, laps, folds=3, inner_folds=2, anchor_laps=3)
    outer_fits = [s for s in seen if len(s) == 4]  # 6 races, 3 folds
    assert len(outer_fits) == 3
    for fold in range(3):
        tested = set(scored.filter(pl.col("fold") == fold)["session_id"].unique())
        assert not tested & outer_fits[fold]


def test_exact_data_gives_near_zero_errors_and_baselines_do_worse() -> None:
    laps = _laps(races=6)
    linear = metrics(
        cross_validate(lambda: model_from_spec({"model": "global_linear"}), laps, 3, 2, 3)
    )
    flat = metrics(cross_validate(lambda: model_from_spec({"model": "flat"}), laps, 3, 2, 3))
    mae = {r["bucket"]: r["mae"] for r in linear.iter_rows(named=True)}
    assert mae["all"] < 0.01
    assert flat.filter(pl.col("bucket") == "all")["mae"][0] > 0.1


def test_horizon_buckets() -> None:
    assert [horizon_bucket(h) for h in (1, 5, 6, 10, 11, 20, 21, 30, 31, 70)] == [
        "1-5",
        "1-5",
        "6-10",
        "6-10",
        "11-20",
        "11-20",
        "21-30",
        "21-30",
        "31+",
        "31+",
    ]
    assert BUCKETS == ("1-5", "6-10", "11-20", "21-30", "31+")
    with pytest.raises(ValueError, match="below"):
        horizon_bucket(0)


def test_intervals_cover_their_nominal_share_of_new_errors() -> None:
    rng = np.random.default_rng(3)

    def errors(n: int) -> pl.DataFrame:
        horizon = rng.integers(1, 40, n)
        return pl.DataFrame(
            {
                "bucket": [horizon_bucket(int(h)) for h in horizon],
                "error": rng.normal(0.0, 0.3 + 0.05 * horizon),
            }
        )

    intervals = HorizonIntervals.calibrate(errors(20000))
    test = errors(20000).with_columns(pred=pl.lit(0.0), y=pl.col("error"))
    scored = intervals.apply(test)
    for level in (0.8, 0.95):
        inside = scored.select(
            (
                (pl.col("y") >= pl.col(f"low_{level}")) & (pl.col("y") <= pl.col(f"high_{level}"))
            ).mean()
        ).item()
        assert inside == pytest.approx(level, abs=0.015)
    assert HorizonIntervals.from_dict(intervals.to_dict()) == intervals


def _table(mae: float) -> list[dict[str, Any]]:
    return [{"bucket": "all", "mae": mae}]


def test_selection_prefers_the_simpler_model_unless_boosting_clearly_wins() -> None:
    tables = {
        "circuit_linear(ridge=1)": _table(0.850),
        "circuit_linear(ridge=2)": _table(0.840),
        "circuit_boosted(ridge=2)": _table(0.835),
    }
    assert choose(tables, 0.01) == "circuit_linear(ridge=2)"
    tables["circuit_boosted(ridge=2)"] = _table(0.80)
    assert choose(tables, 0.01) == "circuit_boosted(ridge=2)"


def _small_config() -> TyreConfig:
    return TyreConfig(folds=3, inner_folds=2)


def test_trained_model_round_trips_and_forecasts(tmp_path: Path) -> None:
    laps = _laps(races=6, noise=0.1)
    spec = {"model": "circuit_linear", "ridge": 1e3, "curvature": False}
    model = train_final(laps, spec, _small_config())
    again = train_final(laps, spec, _small_config())
    assert predictions_equal(model, again, laps)

    path = model.save(tmp_path / "v1")
    loaded = TyreModel.load(path, version=1)
    assert predictions_equal(model, loaded, laps)
    assert loaded.version == 1
    assert loaded.intervals == model.intervals

    forecast_ = loaded.stint_forecast(
        StintQuery(
            "alpha", "soft", lap=10, tyre_age_laps=5, stint_lap=5, track_temp_c=35.0, laps_ahead=12
        )
    )
    assert forecast_.laps_ahead == tuple(range(1, 13))
    assert forecast_.circuit_known
    for level, (low, high) in forecast_.intervals.items():
        assert all(
            lo <= m <= hi for lo, m, hi in zip(low, forecast_.mean_delta_s, high, strict=True)
        ), level
    # Soft wear 0.08 s/lap minus fuel 0.05 s/lap: about +0.03 s per lap.
    assert forecast_.mean_delta_s[-1] == pytest.approx(12 * 0.03, abs=0.1)

    tyre = loaded.tyre_delta("alpha", "soft", [0, 10, 20], reference_age=0, track_temp_c=35.0)
    assert tyre[0] == pytest.approx(0.0, abs=1e-9)
    assert tyre[2] == pytest.approx(20 * synthetic.WEAR["soft"], abs=0.15)
    assert not loaded.stint_forecast(
        StintQuery("nowhere", "hard", 10, 5, 5, 35.0, 3)
    ).circuit_known
    with pytest.raises(ValueError, match="compound"):
        loaded.stint_forecast(StintQuery("alpha", "wet", 10, 5, 5, 35.0, 3))


def test_boosted_model_round_trips(tmp_path: Path) -> None:
    laps = _laps(races=6, noise=0.1)
    spec = {"model": "circuit_boosted", "ridge": 1e3, "curvature": False}
    model = train_final(laps, spec, _small_config())
    loaded = TyreModel.load(model.save(tmp_path / "v1"))
    assert predictions_equal(model, loaded, laps)
