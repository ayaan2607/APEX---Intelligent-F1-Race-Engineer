"""The season check: order of races, weights, corrections and the choice."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import polars as pl
import pytest

from apex.models.season_check import (
    WAYS,
    TyreFamily,
    adapted_model,
    check_family,
    choose,
    copied,
    difference,
    drift,
    logit_shift,
    race_means,
    repeated,
    summary,
)

EVENTS = ["2024-01", "2024-02", "2025-01", "2026-01", "2026-02", "2026-03", "2026-04"]


class Recorder:
    """A model that remembers what it was fitted on; its loss is the number of races."""

    name = "recorder"
    loss = "races"

    def __init__(self) -> None:
        self.fits: list[tuple[list[str], dict[str, int]]] = []
        self.shifts: list[tuple[list[str], list[str]]] = []

    def events(self) -> list[str]:
        return EVENTS

    def fit(self, events: Sequence[str], copies: Mapping[str, int]) -> Any:
        self.fits.append((list(events), dict(copies)))
        return len(events)

    def baselines(self, events: Sequence[str]) -> dict[str, Any]:
        return {"simple": list(events)}

    def score(self, model: Any, events: Sequence[str]) -> pl.DataFrame:
        if isinstance(model, list):
            assert all(e < min(events) for e in model)
            model = 100
        return pl.DataFrame(
            {"event_id": list(events), "loss": [float(model)] * len(events)}
        ).with_columns(inside=pl.lit(None, dtype=pl.Boolean))

    def shift(self, seen: pl.DataFrame, target: pl.DataFrame) -> pl.DataFrame | None:
        self.shifts.append((seen["event_id"].to_list(), target["event_id"].to_list()))
        return target


def test_every_prediction_uses_only_earlier_races() -> None:
    model = Recorder()
    check_family(model, 2026, ["2026-02", "2026-04"], log=lambda _: None)
    history = ["2024-01", "2024-02", "2025-01"]
    assert model.fits[0] == (history, {})  # the old model never sees the new season
    first, second = ["2026-01"], ["2026-01", "2026-02", "2026-03"]
    assert model.fits[1:] == [
        ([*history, *seen], dict.fromkeys(seen, n)) for seen in (first, second) for n in (1, 3, 10)
    ]
    assert model.shifts == [(first, ["2026-02"]), (second, ["2026-04"])]


def test_the_first_race_is_scored_with_the_old_model_only() -> None:
    model = Recorder()
    check = check_family(model, 2026, ["2026-01"], log=lambda _: None)
    assert len(model.fits) == 1
    assert {k: v["loss"].to_list() for k, v in check.races.items()} == {
        w.name: [3.0] for w in WAYS
    }


def test_a_race_without_data_is_reported() -> None:
    check = check_family(Recorder(), 2026, ["2026-02", "2026-09"], log=lambda _: None)
    assert check.skipped == ["2026-09"]
    assert check.report()["ways"]["old"]["races"] == 1


def test_weights_repeat_the_rows_of_new_races_only() -> None:
    rows = pl.DataFrame({"event_id": ["a", "b", "b"], "x": [1, 2, 3]})
    assert repeated(rows, {"b": 3}).sort("x")["x"].to_list() == [1, 2, 2, 2, 3, 3, 3]
    assert repeated(rows, {}).equals(rows)


def test_a_copy_is_a_race_of_its_own() -> None:
    rows = pl.DataFrame({"event_id": ["a", "b"], "group": ["a/x", "b/x"]})
    out = copied(rows, {"b": 3}, ("group",))
    assert out["group"].to_list() == ["a/x", "b/x", "b/x~1", "b/x~2"]
    assert copied(rows, {}, ("group",)).equals(rows)


def test_the_probability_correction_moves_towards_what_happened() -> None:
    p = np.full(4000, 0.1)
    y = np.zeros(4000)
    y[:800] = 1.0  # twice as often as predicted
    move = logit_shift(y, p)
    assert 1.0 / (1.0 + np.exp(-(np.log(0.1 / 0.9) + move))) == pytest.approx(0.2, abs=0.002)
    assert abs(logit_shift(y[:1], p[:1])) < 1.0  # one observation moves it little


def test_a_more_complicated_way_must_win_by_the_margin() -> None:
    def chosen(**losses: float) -> str:
        return choose({k: _scored({"a": [v], "b": [v], "c": [v]}) for k, v in losses.items()})

    assert chosen(old=1.0, refit=0.996, shifted=0.999) == "old"
    assert chosen(old=1.0, refit=0.99, weighted_3=0.988) == "refit"
    assert chosen(old=1.0, refit=1.1, weighted_10=0.9) == "weighted_10"


def test_one_lucky_race_does_not_decide() -> None:
    old = _scored({"a": [1.0], "b": [1.0], "c": [1.0]})
    lucky = _scored({"a": [0.1], "b": [1.01], "c": [1.01]})
    assert choose({"old": old, "refit": lucky}) == "old"


def _scored(losses: dict[str, list[float]]) -> pl.DataFrame:
    rows = [{"event_id": e, "loss": x, "inside": x < 1} for e, v in losses.items() for x in v]
    return race_means(pl.DataFrame(rows))


def test_every_race_counts_the_same() -> None:
    races = _scored({"a": [0.0] * 9, "b": [2.0]})
    assert summary(races) == {"races": 2, "rows": 10, "loss": 1.0, "coverage_0.8": 0.5}


def test_the_difference_is_paired_by_race() -> None:
    ours, theirs = _scored({"a": [1.0], "b": [5.0]}), _scored({"a": [2.0], "b": [6.0]})
    found = difference(ours, theirs)
    assert (found["mean"], found["low"], found["high"]) == (-1.0, -1.0, -1.0)
    assert found["better_races"] == 2


def _stint_errors(events: Sequence[str], slope: float) -> pl.DataFrame:
    rng = np.random.default_rng(1)
    rows = [
        {"event_id": e, "horizon": h, "error": slope * h + rng.normal(0, 0.1)}
        for e in events
        for h in range(1, 21)
        for _ in range(20)
    ]
    frame = pl.DataFrame(rows).with_columns(
        bucket=pl.when(pl.col("horizon") <= 5)
        .then(pl.lit("1-5"))
        .when(pl.col("horizon") <= 10)
        .then(pl.lit("6-10"))
        .otherwise(pl.lit("11-20"))
    )
    return frame.with_columns(
        loss=pl.col("error").abs(), low=pl.lit(-5.0), high=pl.lit(5.0), inside=pl.lit(True)
    )


def test_the_tyre_correction_is_a_slope_and_renews_the_intervals() -> None:
    family = TyreFamily(pl.DataFrame())
    seen = _stint_errors([f"2026-{n:02d}" for n in range(1, 9)], slope=0.05)
    target = _stint_errors(["2026-09"], slope=0.05)
    moved = family.shift(seen, target)
    assert moved is not None
    assert moved["loss"].mean() < 0.3 * target["loss"].mean()  # type: ignore[operator]
    assert moved["high"].max() < 1.0  # type: ignore[operator]
    early = family.shift(seen.filter(pl.col("event_id") <= "2026-02"), target)
    assert early is not None
    assert early["high"].unique().to_list() == [5.0]  # too few races for new intervals


def _season(losses: Sequence[float], year: int = 2026, inside: float = 0.8) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "event_id": [f"{year}-{n:02d}" for n in range(1, len(losses) + 1)],
            "loss": list(losses),
            "inside": [inside] * len(losses),
        }
    )


def test_a_lasting_drop_in_accuracy_is_reported_and_one_bad_race_is_not() -> None:
    before = _season([0.9, 1.0, 1.1, 1.0, 1.0, 1.0], 2025)
    simple = _season([3.0] * 8)
    one_bad = drift(_season([1.0, 1.0, 9.0, 1.0, 1.0, 1.0, 1.0, 1.0]), simple, before)
    assert one_bad["warnings"].list.len().sum() == 0
    lasting = drift(_season([1.0, 1.0, 1.0, *[1.35] * 5]), simple, before)
    warned = [["less accurate than last season"]] * 2
    assert lasting["warnings"].to_list() == [*[[]] * 6, *warned]


def test_other_reasons_to_warn() -> None:
    before = _season([1.0, 1.1, 0.9], 2025)
    found = drift(_season([1.0] * 5, inside=0.6), _season([0.9] * 5), before)
    assert found["warnings"].to_list() == [
        [],
        [],
        [],
        *[["no better than the simple model", "results fall outside the intervals too often"]] * 2,
    ]


def test_the_model_in_use_is_fitted_on_earlier_races_only() -> None:
    family = Recorder()
    history, seen = EVENTS[:3], EVENTS[3:5]
    assert adapted_model(family, "weighted_3", 2026, "2026-03") == (5, history + seen)
    assert family.fits == [(history + seen, dict.fromkeys(seen, 3))]
    assert adapted_model(family, "old", 2026, "2026-03") == (3, history)


def test_only_the_overtaking_model_can_be_used_shifted() -> None:
    with pytest.raises(ValueError, match="recorder"):
        adapted_model(Recorder(), "shifted", 2026, "2026-03")
