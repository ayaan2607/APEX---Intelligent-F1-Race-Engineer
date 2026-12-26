"""Stop policy: training rows, the two models and the table for the simulator."""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models import stop_policy
from apex.models.stop_policy import (
    COMPOUNDS,
    NEW_SET_LAPS,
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


def _shifted_rows() -> pl.DataFrame:
    """Under a new safety car one car in ten on a nearly new set stops; of the others, most do."""
    rows = stop_rows(features(races=12))
    first = pl.col("status") == "sc_first"
    young = rows.filter(first).with_columns(
        age=pl.lit(3.0),
        pits=pl.int_range(pl.len()) % 10 == 0,
        next_compound=pl.lit("hard"),
    )
    old = first & (pl.col("age") > NEW_SET_LAPS) & (pl.int_range(pl.len()) % 10 > 0)
    return pl.concat([rows.with_columns(pits=pl.col("pits") | old), young], how="vertical_relaxed")


def test_the_shift_changes_first_safety_car_laps_and_nothing_else() -> None:
    rows = _shifted_rows()
    off, on = StopPolicy(sc_shift=False).fit(rows), StopPolicy(sc_shift=True).fit(rows)
    assert on.coef == off.coef
    young, old = on.shifts
    assert young < 0 < old
    a, b = (m.curve(LAPS).logit for m in (off, on))
    k = STATUSES.index("sc_first")
    np.testing.assert_allclose(
        b[k, ..., : NEW_SET_LAPS + 1, :] - a[k, ..., : NEW_SET_LAPS + 1, :], young
    )
    np.testing.assert_allclose(
        b[k, ..., NEW_SET_LAPS + 1 :, :] - a[k, ..., NEW_SET_LAPS + 1 :, :], old
    )
    others = [i for i in range(len(STATUSES)) if i != k]
    np.testing.assert_array_equal(b[others], a[others])
    same = rows.filter(pl.col("status") != "sc_first")
    np.testing.assert_array_equal(on.predict(same), off.predict(same))


def test_the_shift_works_with_the_other_options_and_is_stored() -> None:
    rows = _shifted_rows()
    model = StopPolicy(first=True, sc_shift=True, gap="green").fit(rows)
    assert StopPolicy.from_dict(model.to_dict()) == model
    curve = model.curve(LAPS)
    far = rows.sample(60, seed=2).with_columns(gap_ahead_s=pl.lit(None, dtype=pl.Float64))
    assert (far["status"] == "sc_first").any()
    logit = [
        curve.logit[
            STATUSES.index(r["status"]),
            COMPOUNDS.index(r["compound"]),
            int(r["need"]),
            min(r["stops"], 2),
            int(r["age"]),
            r["lap"],
        ]
        + curve.covered * r["covered"]
        for r in far.iter_rows(named=True)
    ]
    np.testing.assert_allclose(1 / (1 + np.exp(-np.array(logit))), model.predict(far), atol=1e-5)
    # Older files do not name the option: it was off.
    assert "sc_shift" not in StopPolicy(sc_shift=False).fit(rows).to_dict()


def test_without_a_safety_car_there_is_nothing_to_shift() -> None:
    green = stop_rows(features(races=4)).filter(pl.col("status") == "green")
    model = StopPolicy(sc_shift=True).fit(green)
    assert model.shifts == []
    assert StopPolicy.from_dict(model.to_dict()) == model


@pytest.mark.parametrize("stopped", [None, False, True])
def test_a_group_without_both_outcomes_is_not_shifted(stopped: bool | None) -> None:
    """No car, no stop or only stops: such a group has no finite best value."""
    rows = _shifted_rows()
    young = (pl.col("status") == "sc_first") & (pl.col("age") <= NEW_SET_LAPS)
    if stopped is None:
        rows = rows.filter(~young)
    else:
        rows = rows.with_columns(
            pits=pl.when(young).then(pl.lit(stopped)).otherwise(pl.col("pits"))
        )
    shifts = StopPolicy(sc_shift=True).fit(rows).shifts
    assert shifts[0] == 0.0
    assert 0.0 < shifts[1] < 10.0


def test_the_default_follows_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = StopPolicy(sc_shift=False).fit(stop_rows(features(races=3))).to_dict()
    for value in (False, True):
        monkeypatch.setattr(stop_policy, "SC_SHIFT", value)
        assert StopPolicy().sc_shift is value
        assert not StopPolicy.from_dict(stored).sc_shift
