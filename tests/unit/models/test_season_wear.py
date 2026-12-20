"""The tyre curve updated with the season's own races."""

from __future__ import annotations

import numpy as np
import polars as pl
import pytest

from apex.models.season_wear import (
    OLD,
    VERSIONS,
    choose_version,
    fit_curve,
    soft_wears_less,
    updated_tyre,
    wear_change,
    wear_errors,
    wear_test,
)

WEAR = {"soft": 0.08, "medium": 0.05, "hard": 0.03}


def _season(year: int, races: int, soft: float, seed: int = 1) -> pl.DataFrame:
    """Clean laps with a known wear rate per compound; cars stop at different laps."""
    rng = np.random.default_rng(seed)
    wear = {**WEAR, "soft": soft}
    rows = []
    for race in range(1, races + 1):
        for car in range(8):
            first, second = [("soft", "hard"), ("medium", "soft"), ("hard", "medium")][car % 3]
            stop = 18 + 2 * car
            for lap in range(2, 51):
                stint = 1 if lap <= stop else 2
                age = lap if stint == 1 else lap - stop
                compound = first if stint == 1 else second
                rows.append(
                    {
                        "session_id": f"{year}-{race:02d}-R",
                        "season": year,
                        "circuit_id": f"c{race % 2}",
                        "driver_id": f"d{car}",
                        "group": f"{year}-{race:02d}-d{car}",
                        "stint": stint,
                        "lap": lap,
                        "compound": compound,
                        "age": age,
                        "stint_lap": min(age, 5),
                        "track_temp_c": 35.0,
                        "traffic_1s": False,
                        "traffic_2s": False,
                        "traffic_3s": False,
                        "y": 90.0
                        + car * 0.1
                        - 0.03 * lap
                        + wear[compound] * age
                        + float(rng.normal(0, 0.05)),
                    }
                )
    return pl.DataFrame(rows)


EARLIER = _season(2023, 4, WEAR["soft"])
OLD_CURVE = fit_curve(EARLIER)


def test_the_change_of_the_wear_rate_is_found() -> None:
    change = wear_change(OLD_CURVE, _season(2024, 4, 0.04, seed=2))
    assert change["wear_soft"] == pytest.approx(-0.04, abs=0.01)
    assert change["wear_medium"] == pytest.approx(0.0, abs=0.01)


@pytest.mark.parametrize("version", [v for v in VERSIONS if v != OLD])
def test_every_update_moves_towards_the_new_season(version: str) -> None:
    season = _season(2024, 5, 0.04, seed=2)
    before, race = (
        season.filter(pl.col("session_id") < "2024-05-R"),
        season.filter(pl.col("session_id") == "2024-05-R"),
    )
    new = updated_tyre(version, OLD_CURVE, before, EARLIER, fit_curve)
    soft = pl.col("compound") == "soft"
    was = wear_errors(OLD_CURVE, race).filter(soft)["error"].mean()
    now = wear_errors(new, race).filter(soft)["error"].mean()
    assert isinstance(was, float)
    assert isinstance(now, float)
    assert now < was


def test_without_races_so_far_the_old_curve_stays() -> None:
    for version in VERSIONS:
        assert updated_tyre(version, OLD_CURVE, EARLIER.head(0), EARLIER, fit_curve) is OLD_CURVE
    with pytest.raises(ValueError, match="unknown version"):
        updated_tyre("refit_5", OLD_CURVE, EARLIER, EARLIER, fit_curve)


def test_the_soft_limit_rises_only_with_clear_evidence() -> None:
    assert soft_wears_less(OLD_CURVE, _season(2024, 5, 0.04, seed=2))
    assert not soft_wears_less(OLD_CURVE, _season(2024, 3, 0.04, seed=2)), "too few races"
    assert not soft_wears_less(OLD_CURVE, _season(2024, 5, 0.12, seed=2)), "they wear more"


def test_a_race_is_judged_only_with_races_before_it() -> None:
    season = _season(2024, 3, 0.04, seed=2)
    races = ["2024-01-R", "2024-02-R"]
    full = wear_test(EARLIER, season, races)
    cut = wear_test(EARLIER, season.filter(pl.col("session_id") <= "2024-02-R"), races)
    assert full.equals(cut)
    first = full.filter((pl.col("session_id") == "2024-01-R") & (pl.col("compound") == "all"))
    assert first["error"].n_unique() == 1, "nothing to learn from yet"


def test_a_later_version_must_be_clearly_and_usually_better() -> None:
    flat = np.array([1.0, 1.0, 1.0])
    errors = {v: flat for v in VERSIONS}
    assert choose_version(errors) == OLD
    assert choose_version({**errors, "refit_3": np.array([0.9, 0.9, 1.0])}) == "refit_3"
    assert choose_version({**errors, "refit_3": np.array([0.1, 1.1, 1.1])}) == OLD
