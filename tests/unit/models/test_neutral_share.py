"""Design check of the in-season neutralised share."""

from __future__ import annotations

import polars as pl
import pytest

from apex.models.neutral_share import check_share, choose_share, compare, passes
from apex.models.season_check import PitLossFamily


def _stops() -> pl.DataFrame:
    """2018: green 20 s, neutralised 10 s. 2019: neutralised stops cost 18 s."""
    rows = []
    for season, neutral in ((2018, 10.0), (2019, 18.0)):
        for race in (1, 2, 3):
            session = f"{season}-0{race}-R"
            for _ in range(4):
                rows.append((session, season, "green", 20.0))
            if not (season == 2019 and race == 2):
                rows.append((session, season, "neutralised", neutral))
    return pl.DataFrame(
        [
            {
                "session_id": s,
                "circuit_id": "c",
                "season": y,
                "driver_id": f"d{i}",
                "lap": 10,
                "condition": c,
                "loss": loss,
            }
            for i, (s, y, c, loss) in enumerate(rows)
        ]
    )


def test_only_races_with_a_neutralised_stop_count_and_the_first_equals_old() -> None:
    races = check_share(_stops(), 2019, [1.0], log=lambda _: None)
    assert races["event_id"].to_list() == ["2019-01", "2019-03"]
    first, third = races.rows(named=True)
    assert first["k_1"] == pytest.approx(first["old"])
    # Before race 3 one stop of 0.9 is blended with the prior 0.5 at equal weight.
    assert third["old"] == pytest.approx(8.0)
    assert third["k_1"] == pytest.approx(18.0 - 20.0 * 0.7)


def test_the_rule_needs_a_margin_and_more_than_half_of_the_races() -> None:
    races = pl.DataFrame(
        {
            "old": [10.0, 10.0, 10.0, 10.0],
            "k_10": [9.0, 9.0, 10.0, 10.0],
            "k_30": [9.9, 9.9, 9.9, 10.0],
        }
    )
    assert compare(races, "k_10") | {"mean": 0} == {
        "races": 4,
        "mean": 0,
        "against": 10.0,
        "change": pytest.approx(-0.05),
        "better": 2,
        "tied": 2,
        "worse": 0,
    }
    assert not passes(compare(races, "k_10"))
    assert passes(compare(races, "k_30"))
    assert choose_share(races) == "k_30"
    assert choose_share(races.select("old", "k_10")) == "old"


def test_the_family_refit_updates_only_the_share() -> None:
    stops = _stops().with_columns(event_id=pl.col("session_id").str.slice(0, 7))
    family = PitLossFamily(stops, prior_stops=1.0)
    history = ["2018-01", "2018-02", "2018-03"]
    model = family.fit([*history, "2019-01"], {"2019-01": 3})
    assert model.neutral_factor == pytest.approx(0.7)
    assert family.fit(history, {}).neutral_factor == pytest.approx(0.5)
