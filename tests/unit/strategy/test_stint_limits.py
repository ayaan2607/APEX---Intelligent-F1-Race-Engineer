"""Learned stint limits, and the world and rules that judge them."""

from __future__ import annotations

import polars as pl
import pytest

from apex.strategy.limit_eval import choose_limits, loss_of_stints, targets
from apex.strategy.optimiser import PRESENT_LIMITS, candidate_plans, carried
from apex.strategy.stint_limits import learned_limits, race_stints


def _stints(events: list[str], soft: list[int]) -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"event_id": e, "driver_id": f"d{i}", "compound": "soft", "age": a}
            for e in events
            for i, a in enumerate(soft)
        ]
    )


def test_limits_come_only_from_recent_races_before_the_one_advised() -> None:
    long, short = list(range(21, 61)), list(range(1, 41))
    stints = pl.concat([_stints(["2024-01"], short), _stints(["2024-02", "2024-03"], long)])
    assert learned_limits(stints, 0.5, before="2024-02") == (20, 42, 55)
    assert learned_limits(stints, 0.95, before="2024-02")[0] == 38
    assert learned_limits(stints, 0.95, before="2024-03", races=1)[0] == 58
    assert learned_limits(stints, 0.95, before="2024-01") == PRESENT_LIMITS, "nothing known"


def test_few_stints_keep_the_present_limit() -> None:
    assert learned_limits(_stints(["2024-01"], list(range(30, 59))), 0.9) == PRESENT_LIMITS
    with pytest.raises(ValueError, match="quantile"):
        learned_limits(_stints(["2024-01"], [1]), 1.0)


def _laps(session: str, driver: str, compound: str, laps: int, start_age: int = 1) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "session_id": [session] * laps,
            "session_type": ["R"] * laps,
            "driver_id": [driver] * laps,
            "lap": list(range(1, laps + 1)),
            "compound": [compound] * laps,
            "label_compound": [compound] * laps,
            "label_stint_number": [1] * laps,
            "label_tyre_age_laps": list(range(start_age, start_age + laps)),
        }
    )


def test_a_stint_is_as_long_as_its_tyre_is_old() -> None:
    rows = pl.concat(
        [
            _laps("2024-01-R", "a", "soft", 10, start_age=4),
            _laps("2024-01-R", "b", "hard", 4),
            _laps("2024-02-R", "a", "soft", 10),
            _laps("2024-03-R", "a", "intermediate", 10),
        ]
    )
    found = race_stints(rows, frozenset({"2024-02"}))
    assert found.rows() == [("2024-01", "a", "soft", 13)]


def test_longer_limits_allow_staying_out() -> None:
    assert () not in candidate_plans(47, 71, "soft", 5.0, rule_met=True)
    assert () in candidate_plans(47, 71, "soft", 5.0, True, (30, 42, 55))
    assert carried((), 47, 71, "soft", 5.0, True) is None
    assert carried((), 47, 71, "soft", 5.0, True, (30, 42, 55)) == ()


def test_the_loss_of_old_tyres_is_measured_against_the_stints_own_laps() -> None:
    rows = [
        {
            "session_id": "s",
            "driver_id": f"{c}{i}",
            "stint": 1,
            "compound": c,
            "lap": lap,
            "full": lap,
            "missed": 1.0 + (0.5 if c == "soft" and lap >= 21 else 0.0),
        }
        for c, cars in (("soft", 20), ("hard", 30))
        for i in range(cars)
        for lap in range(1, 29)
    ]
    loss = loss_of_stints(pl.DataFrame(rows))
    assert loss["soft"] == pytest.approx((0.0, 0.5, 0.5, 0.5)), "the last group has no stints"
    assert loss["hard"] == (0.0, 0.0, 0.0, 0.0)
    assert loss["medium"] == (0.0, 0.0, 0.0, 0.0)


def _scores(year: int, change: float, neutral: float = 0.0) -> pl.DataFrame:
    names = ("soft_30", "learned_90", "learned_95", "learned_99")
    return pl.DataFrame(
        [
            {"event_id": f"{year}-01", "kind": kind, "present": 5.0}
            | {n: 5.0 + (extra if n == "learned_95" else -1.0) for n in names}
            for kind, extra in (("scheduled", change), ("neutral", neutral or change))
        ]
    )


def test_the_choice_needs_a_gain_and_no_losing_season() -> None:
    assert choose_limits({2023: _scores(2023, 0.0), 2024: _scores(2024, 0.2)}) == "learned_95"
    assert choose_limits({2023: _scores(2023, -0.1), 2024: _scores(2024, 0.9)}) is None
    assert choose_limits({2023: _scores(2023, 0.04), 2024: _scores(2024, 0.04)}) is None


def test_targets_are_judged_one_by_one() -> None:
    found = targets({2025: _scores(2025, -0.02), 2026: _scores(2026, 0.1, 0.4)}, "learned_95", 1.3)
    assert found == {
        "all_advice": True,
        "neutral_2026": True,
        "against_teams": False,
        "speed": False,
    }
