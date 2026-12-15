"""The correction of simulated undercut probabilities, on synthetic attempts."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.window_calibration import WindowCalibration, evaluate_calibration


def scored(n: int = 600, slope: float = 0.5, seed: int = 1) -> pl.DataFrame:
    """Attempts whose simulated log-odds are too extreme and ignore the gap."""
    rng = np.random.default_rng(seed)
    logit = rng.normal(0.0, 2.0, n)
    gap = rng.uniform(0.2, 5.0, n)
    true = 1.0 / (1.0 + np.exp(-(1.8 + slope * logit - 0.8 * gap)))
    return pl.DataFrame(
        {
            "p_predicted": 1.0 / (1.0 + np.exp(-logit)),
            "gap_s": gap,
            "success": rng.random(n) < true,
            "season": [2023 + i % 2 for i in range(n)],
        }
    )


def test_fit_recovers_the_distortion() -> None:
    model = WindowCalibration().fit(scored(6000))
    assert model.coef == pytest.approx([1.8, 0.5, -0.8], abs=0.15)
    assert model.seasons == (2023, 2024)


def test_correction_keeps_the_order_and_handles_certainty() -> None:
    model = WindowCalibration().fit(scored())
    p = model.apply(np.array([0.0, 0.2, 0.5, 0.9, 1.0]), np.full(5, 2.0))
    assert (np.diff(p) > 0).all()
    assert (p > 0).all()
    assert (p < 1).all()
    near, far = model.apply(np.array([0.5, 0.5]), np.array([0.5, 4.5]))
    assert near > far


def test_refuses_probabilities_that_do_not_rank_outcomes() -> None:
    with pytest.raises(ValueError, match="do not rank"):
        WindowCalibration().fit(scored(slope=-0.5))
    with pytest.raises(ValueError, match="no scored attempts"):
        WindowCalibration().fit(scored().clear())
    with pytest.raises(ValueError, match="not fitted"):
        WindowCalibration().apply(np.array([0.5]), np.array([1.0]))


def test_round_trip_and_unknown_terms() -> None:
    model = WindowCalibration().fit(scored())
    data = model.to_dict()
    assert WindowCalibration.from_dict(data) == model
    with pytest.raises(ValueError, match="other terms"):
        WindowCalibration.from_dict({**data, "terms": ["intercept", "logit_p"]})


def test_evaluation_holds_out_whole_seasons() -> None:
    frame = scored()
    report = evaluate_calibration(frame)
    pooled = report["pooled"]
    assert set(report["seasons"]) == {"2023", "2024"}
    assert pooled["calibrated"]["n"] == frame.height
    assert pooled["calibrated"]["log_loss"] < pooled["raw"]["log_loss"]
    assert pooled["calibrated"]["log_loss"] < pooled["gap_logistic"]["log_loss"]
    # The baseline of a season is the success rate of the other season.
    train = frame.filter(pl.col("season") == 2024)
    rate = report["seasons"]["2023"]["rate"]["mean_prediction"]
    assert rate == pytest.approx(train["success"].to_numpy().mean(), abs=1e-4)
    with pytest.raises(ValueError, match="two seasons"):
        evaluate_calibration(train)
