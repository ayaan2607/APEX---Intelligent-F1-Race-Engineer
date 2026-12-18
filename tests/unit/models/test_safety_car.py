"""Safety-car hazard data and model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from apex.models.protocols import HazardQuery
from apex.models.safety_car import (
    SafetyCarModel,
    checkpoint_outcomes,
    deployments,
    evaluate_safety_car,
    hazard_laps,
    logistic_fit,
)

START = datetime(2024, 3, 2, 15, tzinfo=UTC)


def _messages(rows: list[tuple[str, int, str, str | None, str | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"session_id": s, "lap_number": lap, "message": m, "flag": f, "scope": sc}
            for s, lap, m, f, sc in rows
        ],
        schema={
            "session_id": pl.String,
            "lap_number": pl.Int64,
            "message": pl.String,
            "flag": pl.String,
            "scope": pl.String,
        },
    )


def test_deployments_parse_sc_vsc_and_red() -> None:
    messages = _messages(
        [
            ("2024-01-R", 5, "SAFETY CAR DEPLOYED", None, None),
            ("2024-01-R", 8, "SAFETY CAR IN THIS LAP", None, None),
            ("2024-01-R", 20, "VIRTUAL SAFETY CAR DEPLOYED", None, None),
            ("2024-01-R", 25, "VSC DEPLOYED", None, None),  # wording since 2026
            ("2024-01-R", 26, "VSC ENDING", None, None),
            ("2024-01-R", 30, "RED FLAG", "RED", "Track"),
            ("2024-01-R", 31, "YELLOW IN SECTOR 2", "YELLOW", "Sector"),
            ("2026-01-R", 40, "RED FLAG - RACE SUSPENDED", None, None),
        ]
    )
    found = deployments(messages)
    assert found.select("lap", "kind").rows() == [
        (5, "SC"),
        (20, "VSC"),
        (25, "VSC"),
        (30, "RED"),
        (40, "RED"),
    ]


def _race(
    session_id: str, statuses: dict[int, str], laps: int = 20, rain_at_start: bool = False
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Leader feature rows, lap times and weather of one race."""
    feature_rows, lap_rows = [], []
    for lap in range(1, laps + 1):
        lap_rows.append({"session_id": session_id, "lap": lap, "y": 90.0})
        if lap == 1:
            continue
        feature_rows.append(
            {
                "session_id": session_id,
                "circuit_id": "alpha",
                "season": 2024,
                "lap": lap,
                "order_at_line": 1,
                "cutoff_utc": START + timedelta(seconds=90 * (lap - 1)),
                "track_status": statuses.get(lap, "green"),
                "rainfall": False,
            }
        )
    weather = [
        {
            "session_id": session_id,
            "time_utc": START - timedelta(seconds=30),
            "rainfall": rain_at_start,
        },
        {"session_id": session_id, "time_utc": START + timedelta(seconds=30), "rainfall": False},
    ]
    return pl.DataFrame(feature_rows), pl.DataFrame(lap_rows), pl.DataFrame(weather)


def test_hazard_laps_mark_risk_restart_and_lap_one() -> None:
    features, laps, weather = _race(
        "2024-01-R", {6: "safety_car", 7: "safety_car"}, rain_at_start=True
    )
    messages = _messages([("2024-01-R", 5, "SAFETY CAR DEPLOYED", None, None)])
    rows = hazard_laps(features, laps, messages, weather)
    by_lap = {r["lap"]: r for r in rows.iter_rows(named=True)}
    assert by_lap[1]["at_risk"]
    assert by_lap[1]["rain"]  # the sample before the start
    assert by_lap[5]["event"] == "SC"
    assert by_lap[5]["at_risk"]
    assert not by_lap[6]["at_risk"]
    assert by_lap[8]["laps_since_neutral"] == 1
    assert by_lap[4]["laps_since_neutral"] == 999
    assert by_lap[20]["phase"] == pytest.approx(1.0)


def test_hazard_inputs_do_not_depend_on_later_laps() -> None:
    features, laps, weather = _race("2024-01-R", {})
    messages = _messages([])
    before = hazard_laps(features, laps, messages, weather).filter(pl.col("lap") <= 10)
    changed = features.with_columns(
        track_status=pl.when(pl.col("lap") > 10).then(pl.lit("red")).otherwise("track_status")
    )
    later = _messages([("2024-01-R", 15, "SAFETY CAR DEPLOYED", None, None)])
    after = hazard_laps(changed, laps, later, weather).filter(pl.col("lap") <= 10)
    inputs = ["lap", "rain", "laps_since_neutral", "at_risk", "event"]
    assert before.select(inputs).equals(after.select(inputs))


def test_logistic_fit_recovers_coefficients() -> None:
    rng = np.random.default_rng(1)
    x = np.column_stack([np.ones(20000), rng.normal(size=20000)])
    p = 1 / (1 + np.exp(-(x @ np.array([-2.0, 1.0]))))
    y = (rng.random(20000) < p).astype(float)
    coef = logistic_fit(x, y, np.zeros(len(y)), l2=0.0)
    assert coef == pytest.approx([-2.0, 1.0], abs=0.08)


def _simulated(races: int = 120, seed: int = 0) -> pl.DataFrame:
    """At-risk laps: 15 % chance on lap 1, 1 % later; circuit beta twice as risky later."""
    rng = np.random.default_rng(seed)
    rows = []
    for r in range(races):
        circuit = "beta" if r % 2 else "alpha"
        for lap in range(1, 51):
            rate = 0.15 if lap == 1 else (0.02 if circuit == "beta" else 0.01)
            event = rng.random() < rate
            rows.append(
                {
                    "session_id": f"{2022 + r % 3}-{r:03d}-R",
                    "circuit_id": circuit,
                    "season": 2022 + r % 3,
                    "lap": lap,
                    "total_laps": 50,
                    "phase": lap / 50,
                    "rain": False,
                    "laps_since_neutral": 999,
                    "at_risk": True,
                    "event": ("SC" if lap == 1 or rng.random() < 0.5 else "VSC")
                    if event
                    else None,
                    "red": False,
                }
            )
    return pl.DataFrame(rows)


def test_logistic_learns_lap_one_and_circuit_and_beats_constant() -> None:
    rows = _simulated()
    model = SafetyCarModel()
    model.fit(rows)
    start = model.deployment(HazardQuery("alpha", lap=1, total_laps=50))
    later_alpha = model.deployment(HazardQuery("alpha", lap=20, total_laps=50))
    later_beta = model.deployment(HazardQuery("beta", lap=20, total_laps=50))
    assert start.any > 5 * later_alpha.any
    assert later_beta.any > later_alpha.any
    assert start.safety_car == pytest.approx(start.any)  # lap-1 events are all SC here
    assert later_alpha.safety_car + later_alpha.virtual_safety_car == pytest.approx(
        later_alpha.any
    )
    report = evaluate_safety_car(
        rows, {"constant": {"kind": "constant"}, "logistic": {"kind": "logistic"}}
    )
    loss = {n: m["per_lap"]["all"]["log_loss"] for n, m in report["models"].items()}
    assert loss["logistic"] < loss["constant"]


def test_predictions_ignore_outcomes_and_round_trip() -> None:
    rows = _simulated()
    model = SafetyCarModel()
    model.fit(rows)
    shuffled = rows.with_columns(event=pl.col("event").shuffle(seed=3))
    assert np.array_equal(model.predict(rows), model.predict(shuffled))
    again = SafetyCarModel.from_dict(model.to_dict())
    assert np.allclose(again.predict(rows), model.predict(rows))
    rest = model.remaining("alpha", from_lap=40, total_laps=50)
    assert 0 < rest["any"] < 1
    assert rest["any"] >= max(rest["sc"], rest["vsc"])
    with pytest.raises(ValueError, match="unknown safety-car model"):
        SafetyCarModel(kind="poisson")


def test_checkpoint_outcomes_look_forward_only() -> None:
    rows = _simulated(races=6)
    outcomes = checkpoint_outcomes(rows, np.full(rows.height, 0.01))
    late = outcomes.filter(pl.col("checkpoint") == 0.75)
    expected = 1 - 0.99 ** len(range(37, 51))
    assert late["predicted"].to_numpy() == pytest.approx(expected)
