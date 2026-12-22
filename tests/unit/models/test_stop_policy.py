"""Stop policy: training rows, the two models and the table for the simulator."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models.stop_policy import (
    COMPOUNDS,
    STATUSES,
    StopPolicy,
    evaluate_stop_policy,
    stop_rows,
)

LAPS = 40


def features(races: int = 8, cars: int = 12, seed: int = 1) -> pl.DataFrame:
    """Races in which stops become likely with tyre age and under a safety car."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, Any]] = []
    for race in range(races):
        session = f"202{3 + race % 2}-{race + 1:02d}-R"
        sc = int(rng.integers(8, 30))
        for k in range(cars):
            compound, age, stops = "medium", 1, 0
            used = ["medium"]
            for lap in range(1, LAPS + 1):
                neutral = sc <= lap < sc + 3
                worst = "safety_car" if neutral else "green"
                p = 0.0 if lap >= LAPS - 2 or stops else 1 / (1 + np.exp(4 - 0.25 * age))
                if lap == sc and not stops:
                    p = 0.6
                pits = bool(rng.random() < p)
                rows.append(
                    {
                        "session_id": session,
                        "session_type": "R",
                        "season": int(session[:4]),
                        "circuit_id": f"c{race % 3}",
                        "driver_id": f"d{k}",
                        "lap": lap,
                        "compound": compound,
                        "label_compound": compound,
                        "compounds_used": list(used),
                        "tyre_history_doubtful": False,
                        "tyre_age_laps": age,
                        "pit_stops": stops,
                        "order_at_line": k + 1,
                        "interval_to_ahead_at_line_ms": 2000,
                        "track_status": "safety_car" if neutral and lap > sc else "green",
                        "label_track_status_worst": worst,
                        "label_is_pit_in_lap": pits,
                        "pit_source": "recorded",
                    }
                )
                age += 1
                if pits:
                    compound, age, stops = "hard", 1, stops + 1
                    used.append("hard")
    return pl.DataFrame(rows)


def test_rows_leave_out_the_lap_after_a_stop_and_the_last_lap() -> None:
    frame = features(races=1)
    rows = stop_rows(frame)
    pits = frame.filter(pl.col("label_is_pit_in_lap")).select("driver_id", pl.col("lap") + 1)
    assert pits.join(rows, on=["driver_id", "lap"], how="inner").is_empty()
    assert rows["lap"].min() == 2
    assert rows["lap"].max() == LAPS - 1
    assert set(rows["status"].unique().to_list()) == {"green", "sc", "sc_first"}
    # The rule is open until another compound has been used.
    assert rows.filter(pl.col("compound") == "medium")["need"].all()
    assert not rows.filter(pl.col("compound") == "hard")["need"].any()
    stopped = rows.filter(pl.col("pits"))
    assert set(stopped["next_compound"].unique().to_list()) == {"hard"}


def test_a_wet_tyre_on_lap_1_lifts_the_two_compound_rule() -> None:
    frame = features(races=1)
    wet_start = frame.with_columns(
        compounds_used=pl.when(pl.col("driver_id") == "d0")
        .then(pl.col("compounds_used").list.concat(pl.lit(["intermediate"])))
        .otherwise(pl.col("compounds_used"))
    )
    rows = stop_rows(wet_start)
    assert not rows.filter(pl.col("driver_id") == "d0")["need"].any()
    others = rows.filter((pl.col("driver_id") != "d0") & (pl.col("compound") == "medium"))
    assert others["need"].all()


def test_cars_with_a_doubtful_tyre_history_are_left_out() -> None:
    frame = features(races=1).with_columns(tyre_history_doubtful=pl.col("driver_id") == "d0")
    assert "d0" not in stop_rows(frame)["driver_id"].to_list()


def test_races_with_inferred_stops_are_left_out() -> None:
    frame = features(races=2)
    first = pl.col("session_id") == "2023-01-R"
    frame = frame.with_columns(
        pit_source=pl.when(first).then(pl.lit("inferred")).otherwise(pl.col("pit_source"))
    )
    assert stop_rows(frame)["session_id"].unique().to_list() == ["2024-02-R"]


def test_covered_marks_the_car_whose_follower_has_just_stopped() -> None:
    frame = features(races=1, cars=2).with_columns(
        label_is_pit_in_lap=(pl.col("driver_id") == "d1") & (pl.col("lap") == 10)
    )
    rows = stop_rows(frame).filter(pl.col("covered"))
    assert rows.select("driver_id", "lap").rows() == [("d0", 11)]


def test_logistic_learns_age_and_safety_car_and_beats_the_rate() -> None:
    rows = stop_rows(features(races=12))
    events = sorted(rows["event_id"].unique().to_list())
    report = evaluate_stop_policy(rows, events[:9], events[9:], folds=3)
    assert report["chosen"] == "logistic"
    for section in ("cv", "forward"):
        assert report[section]["logistic"]["log_loss"] < report[section]["rate"]["log_loss"]
    model = StopPolicy().fit(rows)
    curve = model.curve(LAPS)
    medium = COMPOUNDS.index("medium")
    assert curve.logit.shape == (len(STATUSES), 3, 2, 3, curve.logit.shape[4], LAPS + 1)
    assert curve.logit[0, medium, 1, 0, 20, 20] > curve.logit[0, medium, 1, 0, 5, 20]
    first = STATUSES.index("sc_first")
    assert curve.logit[first, medium, 1, 0, 10, 15] > curve.logit[0, medium, 1, 0, 10, 15]


def test_the_table_agrees_with_the_model() -> None:
    rows = stop_rows(features())
    for kind in ("rate", "logistic"):
        model = StopPolicy(kind).fit(rows)
        curve = model.curve(LAPS)
        some = rows.sample(50, seed=1)
        expected = model.predict(some)
        got = []
        for r in some.iter_rows(named=True):
            logit = curve.logit[
                STATUSES.index(r["status"]),
                COMPOUNDS.index(r["compound"]),
                int(r["need"]),
                min(r["stops"], 2),
                int(r["age"]),
                r["lap"],
            ]
            got.append(1 / (1 + np.exp(-(logit + curve.covered * r["covered"]))))
        np.testing.assert_allclose(got, expected, atol=1e-5)


def test_compound_table_never_refits_the_same_tyre_while_the_rule_is_open() -> None:
    table = np.asarray(StopPolicy().fit(stop_rows(features())).fitted)
    assert table.shape == (3, 2, 3, 3)
    np.testing.assert_allclose(table.sum(axis=-1), 1.0)
    for c in range(3):
        assert (table[c, 1, :, c] == 0).all()


def test_round_trip_and_stale_terms() -> None:
    model = StopPolicy().fit(stop_rows(features(races=3)))
    data = model.to_dict()
    assert StopPolicy.from_dict(data) == model
    with pytest.raises(ValueError, match="other terms"):
        StopPolicy.from_dict({**data, "terms": ["age"]})
