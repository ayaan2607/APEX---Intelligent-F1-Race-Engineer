"""Practice intelligence (M03): data preparation, priors and the weekend interface."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models import practice_data as pdata
from apex.models.practice import (
    PacePrior,
    PracticeModel,
    TyreReference,
    WearPrior,
    form_for,
    practice_pace,
    season_form,
    wear_table,
    weekend_table,
)
from apex.models.practice_registry import (
    PracticeConfig,
    build_practice_data,
    evaluate_practice,
    fit_final,
)
from apex.models.protocols import DriverPaceInputs
from tests.unit.models import practice_synthetic as syn


@pytest.fixture(scope="module")
def laps() -> pl.DataFrame:
    return syn.session_laps()


def test_race_fit_recovers_levels_wear_and_fuel() -> None:
    laps = syn.session_laps(seasons=(2023,), races=2, shock=0.0)
    race = pdata.race_clean_laps(laps.filter(pl.col("session_id") == "2023-02-R"))
    fit = pdata.race_fit(race)
    assert fit is not None
    assert fit["fuel"] == pytest.approx(syn.FUEL, abs=0.01)
    assert fit["wear"]["medium"] == pytest.approx(syn.wear("beta", "medium"), abs=0.01)
    assert fit["wear"]["hard"] == pytest.approx(syn.wear("beta", "hard"), abs=0.01)
    assert fit["offset"]["hard"] == pytest.approx(syn.OFFSET["hard"], abs=0.1)
    levels = np.array([syn.level(d) for d in range(syn.DRIVERS)])
    for d in range(syn.DRIVERS):
        expected = levels[d] - np.median(levels)
        assert fit["drivers"][f"driver_{d}"] == pytest.approx(expected, abs=0.03)


def test_clean_race_laps_drop_lap_one_and_pit_laps(laps: pl.DataFrame) -> None:
    race = pdata.race_clean_laps(laps.filter(pl.col("session_type") == "R"))
    assert race.filter(pl.col("lap") == 1).height == 0
    for d in range(syn.DRIVERS):
        mine = race.filter(pl.col("driver_id") == f"driver_{d}")
        pit_laps = [syn.stop_lap(d), syn.stop_lap(d) + 1]
        assert mine.filter(pl.col("lap").is_in(pit_laps)).height == 0


def test_long_and_short_runs(laps: pl.DataFrame) -> None:
    practice = laps.filter(pl.col("session_type") == "FP2")
    runs = pdata.long_runs(practice)
    # One medium run per driver and weekend; the soft stint is too short.
    assert runs.height == 12 * syn.DRIVERS
    assert set(runs["compound"].to_list()) == {"medium"}
    assert runs["run_laps"].min() == 10
    slope = runs.filter(pl.col("event_id") == "2023-01")["slope"].median()
    assert slope == pytest.approx(syn.wear("alpha", "medium") + syn.FUEL, abs=0.01)
    short = pdata.short_runs(practice)
    best = short.filter(pl.col("event_id") == "2023-01").sort("driver_id")
    assert best["rel_best"].to_list()[0] < 0 < best["rel_best"].to_list()[-1]


def test_wet_sessions_and_unrepresentative_qualifying() -> None:
    frame = pl.DataFrame(
        {
            "session_id": ["a-R"] * 4 + ["b-FP2"] * 20,
            "session_type": ["R"] * 4 + ["FP2"] * 20,
            "driver_id": ["d1", "d2", "d3", "d4"] + ["d1"] * 20,
            "compound": ["intermediate"] * 3 + ["medium"] + ["medium"] * 19 + ["wet"],
        }
    )
    assert pdata.wet_sessions(frame) == ["a-R", "b-FP2"]
    quali = pl.DataFrame(
        {"event_id": ["e"] * 4, "driver_id": ["a", "b", "c", "d"], "y": [80.0, 80.2, 80.4, 95.0]}
    )
    gaps = dict(pdata.qualifying_gaps(quali).select("driver_id", "rel_quali").iter_rows())
    assert gaps["d"] is None
    assert gaps["a"] < 0 < gaps["c"]


def test_form_uses_earlier_races_only() -> None:
    targets = pl.DataFrame(
        {
            "event_id": ["e1", "e1", "e2", "e2", "e3", "e3"],
            "race_start": [1, 1, 2, 2, 3, 3],
            "driver_id": ["a", "b", "a", "b", "a", "c"],
            "team_id": ["t", "t", "t", "t", "t", "t"],
            "rel_pace": [0.01, 0.02, 0.03, 0.04, 0.05, 0.06],
        }
    )
    form = {(e, d): f for e, d, f, _ in season_form(targets).iter_rows()}
    assert form[("e1", "a")] is None
    assert form[("e2", "a")] == pytest.approx(1.0)
    weights = np.array([0.5 ** (1 / 4), 1.0])
    assert form[("e3", "a")] == pytest.approx(np.average([1.0, 3.0], weights=weights))
    # A driver with no races takes the form of team-mates in the same race.
    assert form[("e3", "c")] == form[("e3", "a")]
    # Changing a later race's pace does not change an earlier race's form.
    changed = targets.with_columns(
        rel_pace=pl.when(pl.col("event_id") == "e2").then(9.0).otherwise(pl.col("rel_pace"))
    )
    again = {(e, d): f for e, d, f, _ in season_form(changed).iter_rows()}
    assert again[("e2", "a")] == form[("e2", "a")]
    assert form_for({}, [("x", "t")]) == {"x": (None, 0)}


def _table(laps: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    data = build_practice_data(laps)
    ref = TyreReference.from_tyres(data.tyres)
    pace = practice_pace(data.runs, data.short, ref)
    return weekend_table(data.targets, data.form, data.quali, pace), data.tyres, data.runs


def test_pace_prior_learns_and_round_trips(laps: pl.DataFrame) -> None:
    table, _, _ = _table(laps)
    assert table["longrun"].null_count() == 0
    assert table.select(pl.corr("longrun", "target")).item() > 0.95
    model = PacePrior("full", inner_folds=3)
    model.fit(table)
    scored = model.score(table)
    assert np.mean(np.abs(scored["error"].to_numpy())) < 0.05
    form_prior = PacePrior("form", inner_folds=3)
    form_prior.fit(table)
    form_only = form_prior.score(table)
    assert np.mean(np.abs(scored["error"].to_numpy())) < np.mean(
        np.abs(form_only["error"].to_numpy())
    )
    again = PacePrior.from_dict(model.to_dict())
    assert np.allclose(again.predict(table), model.predict(table))
    with pytest.raises(ValueError, match="unknown"):
        PacePrior("magic")
    with pytest.raises(ValueError, match="fit it first"):
        PacePrior("full").score(table)


def test_wear_prior_follows_practice_and_round_trips(laps: pl.DataFrame) -> None:
    _, tyres, runs = _table(laps)
    fuel = float(np.median(tyres["fuel"].to_numpy()))
    rows = wear_table(tyres, runs, fuel, min_laps=50)
    assert rows.filter(pl.col("compound") == "medium")["practice_wear"].null_count() == 0
    blend, circuit = WearPrior("blend"), WearPrior("circuit")
    blend.fit(tyres, rows)
    circuit.fit(tyres, rows)
    medium = rows.filter(pl.col("compound") == "medium")
    assert blend.circuits["gamma"]["medium"] == pytest.approx(
        syn.wear("gamma", "medium"), abs=0.01
    )
    target = medium["wear"].to_numpy()
    assert np.all(np.abs(blend.predict(medium) - target) < 0.02)
    assert np.all(circuit.predict(medium) == circuit.baseline(medium))
    again = WearPrior.from_dict(blend.to_dict())
    assert np.allclose(again.predict(medium), blend.predict(medium))
    with pytest.raises(ValueError, match="unknown"):
        WearPrior("magic")


def test_evaluation_beats_form_and_weekend_priors(laps: pl.DataFrame) -> None:
    data = build_practice_data(laps)
    config = PracticeConfig(
        seasons=(2023, 2024), selection_seasons=(2023,), test_seasons=(2024,), folds=3
    )
    report = evaluate_practice(data, config, log=lambda _: None)
    forward = {k: rows[0]["mae_s"] for k, rows in report["pace"]["forward"].items()}
    assert forward["full"] < forward["form"]
    assert set(report["wear"]["leave_one_season_out"]) == {"2023", "2024"}
    model, rows = fit_final(data, report)
    assert rows > 0
    model = PracticeModel.from_dict(model.to_dict())
    inputs = [
        DriverPaceInputs("fast", form=-0.3, quali=-0.3, longrun=-0.3, longrun_laps=10),
        DriverPaceInputs("slow", form=0.3, quali=None, longrun=None, longrun_laps=0),
    ]
    priors = model.weekend_priors("2025-01", "beta", inputs, {"medium": (0.06, 30)})
    fast, slow = priors.drivers
    assert fast.pace_pct.estimate < slow.pace_pct.estimate
    assert fast.pace_pct.low_95 <= fast.pace_pct.low_80 <= fast.pace_pct.estimate
    assert fast.pace_pct.estimate <= fast.pace_pct.high_80 <= fast.pace_pct.high_95
    assert [c.compound for c in priors.compounds] == list(pdata.DRY)
    medium = next(c for c in priors.compounds if c.compound == "medium")
    assert medium.practice_laps == 30
    assert medium.wear.low_80 < medium.wear.estimate < medium.wear.high_80
