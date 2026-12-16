"""Pace model (M02): history without leakage, models, calibration, pace advantage."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models import pace_training
from apex.models.calibration import (
    LEVELS,
    NormalisedQuantiles,
    calibration_metrics,
    conformal_quantile,
    quantile_column,
)
from apex.models.pace import NextLapModel, pace_model_from_spec
from apex.models.pace_data import prepare_pace_laps, with_history
from apex.models.pace_training import (
    AdvantageIntervals,
    PaceConfig,
    PacePredictor,
    advantage_pairs,
    choose,
    cross_validate,
    fit_calibrated,
    train_final,
)
from apex.models.protocols import PaceQuery, PastLap
from tests.unit.models import synthetic

HISTORY = ["race_n", "stint_n", "b0", "r_stint", "r_race", "last_r", "spread"]


def _laps(**kwargs: Any) -> pl.DataFrame:
    return prepare_pace_laps(synthetic.features(**kwargs).lazy()).laps


def _with_r(laps: pl.DataFrame) -> pl.DataFrame:
    return laps.with_columns(r=pl.col("y") - 0.05 * pl.col("age"))


def test_history_uses_only_earlier_laps() -> None:
    laps = _with_r(_laps(races=1, noise=0.2))
    car = laps.filter(pl.col("driver_id") == "driver_1")["lap"].to_list()
    target = car[len(car) // 2]
    changed = laps.with_columns(
        y=pl.when((pl.col("driver_id") == "driver_1") & (pl.col("lap") == target))
        .then(pl.col("y") + 30.0)
        .otherwise(pl.col("y"))
    )
    before = with_history(laps, 3)
    after = with_history(_with_r(changed), 3)
    upto = (pl.col("driver_id") == "driver_1") & (pl.col("lap") <= target)
    assert before.filter(upto).select(HISTORY).equals(after.filter(upto).select(HISTORY))
    later = (pl.col("driver_id") == "driver_1") & (pl.col("lap") > target)
    assert not before.filter(later).select(HISTORY).equals(after.filter(later).select(HISTORY))


@pytest.mark.parametrize("kind", ["persistence", "tyre_persistence", "linear", "boosted"])
def test_a_laps_prediction_does_not_depend_on_its_own_or_later_times(kind: str) -> None:
    laps = _laps(races=6, noise=0.2)
    model = pace_model_from_spec({"model": kind, "race_window": 3})
    model.fit(laps)
    session = laps["session_id"].unique().sort()[0]
    car = laps.filter((pl.col("session_id") == session) & (pl.col("driver_id") == "driver_2"))
    target = car["lap"].to_list()[10]
    changed = laps.with_columns(
        y=pl.when(
            (pl.col("session_id") == session)
            & (pl.col("driver_id") == "driver_2")
            & (pl.col("lap") >= target)
        )
        .then(pl.col("y") + 5.0)
        .otherwise(pl.col("y"))
    )
    key = (
        (pl.col("session_id") == session)
        & (pl.col("driver_id") == "driver_2")
        & (pl.col("lap") == target)
    )
    original = model.score(laps).filter(key)["pred"][0]
    altered = model.score(changed).filter(key)["pred"][0]
    assert original == pytest.approx(altered, abs=1e-9)


def test_tyre_adjustment_removes_wear_that_persistence_misses() -> None:
    laps = _laps(races=6)
    errors = {}
    for kind in ("persistence", "tyre_persistence", "linear"):
        model = pace_model_from_spec({"model": kind, "race_window": 3})
        model.fit(laps)
        scored = model.score(laps).filter(pl.col("stint_n") >= 3)
        errors[kind] = float(np.mean(np.abs(scored["error"].to_numpy())))
    # Exact data: persistence lags the wear and fuel trend; the tyre model removes it.
    assert errors["persistence"] > 0.02
    assert errors["tyre_persistence"] < 0.01
    assert errors["linear"] < 0.02


def test_rows_without_any_earlier_clean_lap_are_not_predicted() -> None:
    laps = _laps(races=1)
    model = pace_model_from_spec({"model": "persistence"})
    scored = model.score(laps)
    first = laps.group_by("group").agg(pl.col("lap").min())
    assert scored.join(first, on=["group", "lap"], how="inner").height == 0
    assert scored.height == laps.height - first.height


def test_unknown_model_kind_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown pace model"):
        NextLapModel(kind="neural")


def test_conformal_quantile_ranks() -> None:
    values = np.arange(1.0, 20.0)  # 19 values
    assert conformal_quantile(values, 0.5) == 10.0
    assert conformal_quantile(values, 0.95) == 19.0
    assert conformal_quantile(values, 0.05) == 1.0
    with pytest.raises(ValueError, match="no values"):
        conformal_quantile(np.array([]), 0.5)


def test_normalised_quantiles_are_calibrated_and_scale_with_the_design() -> None:
    rng = np.random.default_rng(1)

    def sample(n: int) -> tuple[np.ndarray, np.ndarray]:
        noisy = rng.random(n) < 0.5
        design = np.column_stack([noisy, np.ones(n)]).astype(float)
        errors = rng.normal(0.0, np.where(noisy, 2.0, 0.5))
        return errors, design

    errors, design = sample(20000)
    quantiles = NormalisedQuantiles.calibrate(errors, design)
    new_errors, new_design = sample(20000)
    frame = pl.DataFrame({"pred": np.zeros(new_errors.size), "y": new_errors})
    scored = quantiles.apply(frame, new_design).with_columns(error=pl.col("y") - pl.col("pred"))
    noisy = pl.Series(new_design[:, 0] == 1.0)
    table = calibration_metrics(
        scored.with_columns(noisy=noisy), {"noisy": pl.col("noisy"), "quiet": ~pl.col("noisy")}
    )
    for row in table.iter_rows(named=True):
        assert row["calibration_error"] < 0.02, row
        assert abs(row["coverage_0.8"] - 0.8) < 0.02, row
        assert abs(row["coverage_0.95"] - 0.95) < 0.015, row
    widths = {r["group"]: r["width_0.95"] for r in table.iter_rows(named=True)}
    assert widths["noisy"] > 3 * widths["quiet"]
    # Round trip.
    assert NormalisedQuantiles.from_dict(quantiles.to_dict()) == quantiles


def test_calibration_metrics_detect_a_shifted_distribution() -> None:
    rng = np.random.default_rng(2)
    y = rng.normal(0.0, 1.0, 5000)
    quantiles = {lv: float(np.quantile(rng.normal(0.0, 1.0, 200000), lv)) for lv in LEVELS}
    good = pl.DataFrame({"y": y, "pred": np.zeros(y.size)}).with_columns(
        error=pl.col("y") - pl.col("pred"),
        **{quantile_column(lv): pl.lit(q) for lv, q in quantiles.items()},
    )
    shifted = good.with_columns(y=pl.col("y") + 1.0, error=pl.col("error") + 1.0)
    calibrated = calibration_metrics(good, {}).row(0, named=True)
    biased = calibration_metrics(shifted, {}).row(0, named=True)
    assert calibrated["calibration_error"] < 0.02
    assert biased["calibration_error"] > 0.2
    assert biased["quantile_score"] > calibrated["quantile_score"]
    assert biased["bias"] == pytest.approx(calibrated["bias"] + 1.0)


def test_cross_validation_never_scores_a_race_the_model_was_fitted_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    laps = _laps(races=6, noise=0.1)
    fitted: list[set[str]] = []
    original = NextLapModel.fit

    def spy(self: NextLapModel, train: pl.DataFrame) -> None:
        fitted.append(set(train["session_id"].unique().to_list()))
        original(self, train)

    scored_sessions: list[set[str]] = []
    original_score = pace_training.Calibrated.score

    def score_spy(self: pace_training.Calibrated, frame: pl.DataFrame) -> pl.DataFrame:
        scored_sessions.append(set(frame["session_id"].unique().to_list()))
        return original_score(self, frame)

    monkeypatch.setattr(NextLapModel, "fit", spy)
    monkeypatch.setattr(pace_training.Calibrated, "score", score_spy)
    scored = cross_validate({"model": "linear", "race_window": 3}, laps, 3, 2, 7)
    assert set(scored["session_id"].unique().to_list()) == set(laps["session_id"].to_list())
    # Each outer fold: 2 inner fits plus 1 final fit; the final fit excludes the scored races.
    finals = fitted[2::3]
    assert len(finals) == len(scored_sessions) == 3
    for train, test in zip(finals, scored_sessions, strict=True):
        assert not train & test


def test_selection_prefers_linear_unless_boosting_clearly_wins() -> None:
    def table(mae: float) -> list[dict[str, Any]]:
        return [{"group": "all", "mae": mae}]

    tables = {
        "linear(race_window=3)": table(0.50),
        "linear(race_window=5)": table(0.51),
        "boosted(race_window=3)": table(0.497),
    }
    assert choose(tables, 0.01) == "linear(race_window=3)"
    tables["boosted(race_window=3)"] = table(0.49)
    assert choose(tables, 0.01) == "boosted(race_window=3)"


def _pair_frame() -> pl.DataFrame:
    rows = []
    for car, order, pace in (("a", 1, 90.0), ("b", 2, 90.5)):
        for lap in range(10, 20):
            rows.append(
                {
                    "session_id": "s",
                    "driver_id": car,
                    "group": f"s/{car}",
                    "lap": lap,
                    "order_at_line": order,
                    "r": pace,
                    "r_race": pace + 0.1,
                    "last_r": pace - 0.1,
                }
            )
    return pl.DataFrame(rows)


def test_advantage_pairs_compare_a_car_with_the_car_ahead() -> None:
    pairs = advantage_pairs(_pair_frame())
    assert set(pairs["driver_id"]) == {"b"}
    assert set(pairs["ahead_id"]) == {"a"}
    # Realised needs this lap and the next four: laps 10..15 of 10..19.
    assert pairs["lap"].to_list() == list(range(10, 16))
    assert pairs["predicted"].to_list() == pytest.approx([0.5] * 6)
    assert pairs["realised"].to_list() == pytest.approx([0.5] * 6)
    assert pairs["error"].abs().max() == pytest.approx(0.0, abs=1e-9)


def test_advantage_intervals_round_trip() -> None:
    pairs = pl.DataFrame({"error": np.linspace(-1.0, 1.0, 201)})
    bounds = AdvantageIntervals.calibrate(pairs)
    low, high = bounds.bounds[0.8]
    assert low == pytest.approx(-0.8, abs=0.02)
    assert high == pytest.approx(0.8, abs=0.02)
    assert AdvantageIntervals.from_dict(bounds.to_dict()) == bounds


def _history(laps: pl.DataFrame, upto: int) -> tuple[PastLap, ...]:
    car = laps.filter(
        (pl.col("session_id") == laps["session_id"].min()) & (pl.col("driver_id") == "driver_1")
    )
    return tuple(
        PastLap(
            lap=row["lap"],
            compound=row["compound"],
            tyre_age_laps=row["age"],
            stint_number=int(str(row["stint"]).rsplit("/", 1)[1]),
            stint_lap=row["stint_lap"],
            track_temp_c=row["track_temp_c"],
            lap_time_s=row["y"],
            traffic_1s=row["traffic_1s"],
            traffic_2s=row["traffic_2s"],
            traffic_3s=row["traffic_3s"],
        )
        for row in car.filter(pl.col("lap") < upto).iter_rows(named=True)
    )


def test_trained_predictor_round_trips_and_answers_queries(tmp_path: Path) -> None:
    laps = _laps(races=6, noise=0.1)
    config = PaceConfig(folds=3, inner_folds=2)
    predictor, oof = train_final(laps, {"model": "linear", "race_window": 3}, config)
    assert oof.height > 0
    path = predictor.save(tmp_path / "pace")
    loaded = PacePredictor.load(path, version=4)
    assert loaded.version == 4

    history = _history(laps, 20)
    last = history[-1]
    query = PaceQuery(
        circuit_id=str(laps["circuit_id"].min()),
        lap=20,
        compound=last.compound,
        tyre_age_laps=last.tyre_age_laps + 1,
        stint_number=last.stint_number,
        stint_lap=last.stint_lap + 1,
        track_temp_c=35.0,
        last_lap_green=True,
        history=history,
    )
    forecast = loaded.next_lap(query)
    assert forecast == predictor.next_lap(query)
    values = [forecast.quantiles[lv] for lv in LEVELS]
    assert values == sorted(values)
    low, high = forecast.interval(0.8)
    assert low < forecast.median_s < high
    actual = laps.filter(
        (pl.col("session_id") == laps["session_id"].min())
        & (pl.col("driver_id") == "driver_1")
        & (pl.col("lap") == 20)
    )["y"][0]
    assert abs(forecast.median_s - actual) < 1.0

    with pytest.raises(ValueError, match="at least one"):
        loaded.next_lap(replace(query, history=()))
    with pytest.raises(ValueError, match="before the predicted lap"):
        loaded.next_lap(replace(query, lap=5))

    advantage = loaded.pace_advantage(query.circuit_id, history, history)
    assert advantage is not None
    assert advantage.mean_s == pytest.approx(0.0)
    assert loaded.pace_advantage(query.circuit_id, history, ()) is None


def test_boosted_predictor_round_trips(tmp_path: Path) -> None:
    laps = _laps(races=6, noise=0.1)
    calibrated = fit_calibrated({"model": "boosted", "race_window": 3}, laps, 2, 7)
    predictor = PacePredictor(calibrated, AdvantageIntervals())
    loaded = PacePredictor.load(predictor.save(tmp_path / "b"))
    a = predictor.calibrated.score(laps)["pred"].to_numpy()
    b = loaded.calibrated.score(laps)["pred"].to_numpy()
    assert np.allclose(a, b, atol=1e-9)


def test_laps_without_any_earlier_clean_lap_give_an_empty_result(tmp_path: Path) -> None:
    laps = _laps(races=6, noise=0.1)
    calibrated = fit_calibrated({"model": "boosted", "race_window": 3}, laps, 2, 7)
    first = laps.filter(pl.col("lap") == pl.col("lap").min().over("session_id", "driver_id"))
    assert first.height > 0
    scored = calibrated.score(first)
    assert scored.is_empty()
    assert {"pred", "error"} <= set(scored.columns)
