"""Anomaly detector: CUSUM, lagged reference, injection and retirement checks."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.anomaly import (
    AnomalyConfig,
    AnomalyDetector,
    DetectorScale,
    alarm_rate,
    choose_onsets,
    choose_threshold,
    classify_retirements,
    cusum,
    detect,
    detection_summary,
    evaluate_detector,
    inject,
    lagged_errors,
    retirement_check,
)
from apex.models.pace_data import prepare_pace_laps
from apex.models.pace_training import fit_calibrated
from tests.unit.models import synthetic


def test_one_slow_lap_does_not_raise_an_alarm_but_a_sustained_loss_does() -> None:
    groups = ["a"] * 12
    spike = np.array([0.0] * 5 + [50.0] + [0.0] * 6)
    _, alarm = cusum(spike, groups, drift=0.5, clip=2.5, h=4.0)
    assert not alarm.any()
    shift = np.array([0.0] * 5 + [2.0] * 7)
    stat, alarm = cusum(shift, groups, drift=0.5, clip=2.5, h=4.0)
    # 1.5 per lap from lap index 5: above 4 at the third slow lap.
    assert alarm.tolist().index(True) == 7
    assert stat[7] == pytest.approx(4.5)
    assert stat[8] == pytest.approx(1.5)  # restarted after the alarm


def test_cusum_restarts_per_car_and_skips_unknown_laps() -> None:
    z = np.array([2.0, 2.0, np.nan, 2.0, 2.0, 2.0])
    groups = ["a", "a", "a", "b", "b", "b"]
    stat, alarm = cusum(z, groups, drift=0.5, clip=2.5, h=10.0)
    assert stat.tolist() == pytest.approx([1.5, 3.0, 3.0, 1.5, 3.0, 4.5])
    assert not alarm.any()


def _frame(r: list[float]) -> pl.DataFrame:
    n = len(r)
    return pl.DataFrame(
        {
            "session_id": ["s"] * n,
            "driver_id": ["d"] * n,
            "group": ["s/d"] * n,
            "lap": list(range(2, n + 2)),
            "r": r,
            "y": [90.0 + x for x in r],
            "spread": [0.5] * n,
            "stint_n": list(range(n)),
            "last_lap_green": [True] * n,
            "traffic_1s": [False] * n,
            "traffic_2s": [False] * n,
        }
    )


def test_lagged_reference_excludes_the_most_recent_laps() -> None:
    config = AnomalyConfig(gap=3, window=4)
    r = [0.0] * 8 + [10.0] * 4
    lagged = lagged_errors(_frame(r), config)
    errors = lagged["lag_error"].to_list()
    # Not enough reference laps at first (3 needed, from 3 laps back).
    assert errors[:5] == [None] * 5
    # The step at row 8 stays fully visible for three laps: the reference still
    # comes from laps before it.
    assert errors[8:11] == pytest.approx([10.0, 10.0, 10.0])


def test_detector_scale_standardises_to_unit_spread() -> None:
    rng = np.random.default_rng(3)
    frame = _frame(list(rng.normal(0.0, 0.7, 4000)))
    config = AnomalyConfig(gap=1, window=5)
    lagged = lagged_errors(frame, config)
    scale = DetectorScale.fit(lagged)
    z = scale.z(lagged)
    z = z[np.isfinite(z)]
    q75, q25 = np.quantile(z, [0.75, 0.25])
    assert (q75 - q25) == pytest.approx(1.349, rel=0.01)
    assert DetectorScale.from_dict(scale.to_dict()) == scale


def _laps(**kwargs: object) -> pl.DataFrame:
    return prepare_pace_laps(synthetic.features(**kwargs).lazy()).laps  # type: ignore[arg-type]


def test_injection_adds_the_loss_from_the_onset_lap_only() -> None:
    laps = _laps(races=2, noise=0.1)
    config = AnomalyConfig(detection_window=5, min_laps_before=3)
    onsets = choose_onsets(laps, config)
    assert onsets.equals(choose_onsets(laps, config))  # seeded
    assert onsets["group"].n_unique() == onsets.height == laps["group"].n_unique()
    injected = inject(laps, onsets, 0.7)
    delta = injected["y"] - laps["y"]
    expected = laps.join(onsets, on="group").select(
        pl.when(pl.col("lap") >= pl.col("onset_lap")).then(0.7).otherwise(0.0)
    )
    assert delta.to_numpy() == pytest.approx(expected.to_series().to_numpy())


def test_detection_summary_counts_delay_from_the_onset() -> None:
    alarms = pl.DataFrame(
        {
            "group": ["a"] * 6 + ["b"] * 6,
            "lap": list(range(1, 7)) * 2,
            "alarm": [
                False,
                False,
                False,
                False,
                True,
                False,
                True,
                False,
                False,
                False,
                False,
                False,
            ],
        }
    )
    onsets = pl.DataFrame({"group": ["a", "b"], "onset_lap": [3, 3]})
    summary = detection_summary(alarms, onsets, AnomalyConfig(detection_window=5))
    assert summary["detected"] == 1  # a: alarm at lap 5, delay 3; b: only before onset
    assert summary["median_delay_laps"] == 3.0
    assert summary["alarms_before_onset"] == 1


def test_retirements_are_classified_by_race_control_messages() -> None:
    retirements = pl.DataFrame(
        {
            "session_id": ["s", "s", "s"],
            "driver_id": ["x", "y", "z"],
            "car_number": [3, 23, 44],
            "last_lap": [10, 30, 15],
        }
    )
    messages = pl.DataFrame(
        {
            "session_id": ["s", "s", "s"],
            "lap_number": [11, 31, 16],
            "message": [
                "TURN 4 INCIDENT INVOLVING CARS 23 (ALB) AND 31 (OCO) NOTED",  # not car 3
                "TURN 4 INCIDENT INVOLVING CARS 23 (ALB) AND 31 (OCO) NOTED",
                "CAR 44 (HAM) STOPPED AT TURN 10",
            ],
        }
    )
    causes = classify_retirements(retirements, messages)["cause"].to_list()
    assert causes == ["no_incident_message", "incident", "no_incident_message"]


def test_retirement_check_counts_alarms_before_retirement() -> None:
    alarms = pl.DataFrame(
        {
            "session_id": ["s"] * 30,
            "group": ["s/x"] * 15 + ["s/f"] * 15,
            "lap": list(range(1, 16)) * 2,
            "alarm": [False] * 13 + [True, False] + [False] * 15,
        }
    )
    retirements = pl.DataFrame(
        {
            "session_id": ["s"],
            "driver_id": ["x"],
            "car_number": [1],
            "last_lap": [15],
            "cause": ["no_incident_message"],
        }
    )
    check = retirement_check(alarms, retirements)
    assert check["no_incident_message"] == {
        "retirements": 1,
        "with_scored_laps": 1,
        "alarm_before": 1,
    }
    assert check["incident"]["retirements"] == 0
    assert check["finisher_window_rate"] == 0.0


def test_end_to_end_a_large_injected_loss_is_detected() -> None:
    selection = _laps(races=6, noise=0.3, season=2023)
    test = _laps(races=4, noise=0.3, season=2024)
    model = fit_calibrated({"model": "linear", "race_window": 3}, selection, 2, 7)
    oof_model = fit_calibrated({"model": "linear", "race_window": 3}, test, 2, 7)
    selection_scored = oof_model.score(selection)
    config = AnomalyConfig(
        alarm_rates=(5.0,), injected_losses=(3.0,), detection_window=8, min_laps_before=5
    )
    report, scale, thresholds = evaluate_detector(
        selection_scored, test, model.score, None, config
    )
    point = report["operating_points"][0]
    assert point["selection_alarms_per_10h"] <= 5.0
    assert point["injection"]["3.0"]["detection_rate"] >= 0.9
    assert (
        point["injection"]["3.0"]["detection_rate"] > point["injection"]["0.0"]["detection_rate"]
    )
    assert alarm_rate(detect(selection_scored, scale, config, thresholds[0])) <= 5.0
    assert choose_threshold(selection_scored, scale, config, 5.0) == thresholds[0]
    detector = AnomalyDetector(config, scale, thresholds[0], pace_version=3)
    assert AnomalyDetector.from_dict(detector.to_dict()) == detector
