from pathlib import Path

import pytest
from pydantic import ValidationError

from apex.domain.enums import EventFormat, RegulationEra
from apex.domain.rules import era_for_year, load_season_rules, parse_season_rules

REGULATIONS = Path(__file__).parents[3] / "config" / "regulations"

VALID = """
season = 2024
regulation_era = "2022-2025"
[sprint]
format = "sprint_qualifying"
sources = ["a"]
[points]
race = [25, 18, 15]
sprint = [8, 7]
fastest_lap_bonus = 1
fastest_lap_bonus_max_position = 10
sources = ["a"]
[tyres]
dry_race_min_distinct_compounds = 2
top10_start_on_q2_tyres = false
sources = ["a"]
[sources]
a = "https://example.com/rules"
"""


def test_all_seasons_2018_to_2026_load() -> None:
    rules = load_season_rules(REGULATIONS)
    assert sorted(rules) == list(range(2018, 2027))


def test_known_season_facts() -> None:
    rules = load_season_rules(REGULATIONS)
    assert rules[2018].sprint.format is None
    assert rules[2018].points.fastest_lap_bonus == 0
    assert rules[2019].points.fastest_lap_bonus == 1
    assert rules[2021].points.sprint == (3, 2, 1)
    assert rules[2022].points.sprint == (8, 7, 6, 5, 4, 3, 2, 1)
    assert rules[2021].tyres.top10_start_on_q2_tyres is True
    assert rules[2022].tyres.top10_start_on_q2_tyres is False
    assert rules[2023].sprint.format is EventFormat.SPRINT_SHOOTOUT
    assert rules[2025].points.fastest_lap_bonus == 0
    assert rules[2025].override_for("monaco") is not None
    assert rules[2026].override_for("monaco") is None
    assert rules[2026].regulation_era is RegulationEra.ERA_2026


def test_every_season_cites_https_sources() -> None:
    for season_rules in load_season_rules(REGULATIONS).values():
        assert all(str(url).startswith("https://") for url in season_rules.sources.values())


def test_valid_document_parses() -> None:
    assert parse_season_rules(VALID).season == 2024


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ('regulation_era = "2022-2025"', 'regulation_era = "2026-"', "belongs to era"),
        ("race = [25, 18, 15]", "race = [25, 25, 15]", "strictly decreasing"),
        ('sources = ["a"]\n[tyres]', 'sources = ["zzz"]\n[tyres]', "not defined"),
        ("fastest_lap_bonus_max_position = 10\n", "", "exactly when"),
        ("sprint = [8, 7]\n", "", "needs sprint points"),
        ("top10_start_on_q2_tyres = false\n", "", "unknown"),
    ],
)
def test_invalid_documents_rejected(old: str, new: str, message: str) -> None:
    assert old in VALID
    with pytest.raises(ValidationError, match=message):
        parse_season_rules(VALID.replace(old, new, 1))


def test_unknown_value_accepted_when_explained() -> None:
    text = VALID.replace("top10_start_on_q2_tyres = false\n", "") + (
        '[unknown]\n"tyres.top10_start_on_q2_tyres" = "not verified"\n'
    )
    assert parse_season_rules(text).tyres.top10_start_on_q2_tyres is None


def test_file_name_must_match_season(tmp_path: Path) -> None:
    (tmp_path / "2023.toml").write_text(VALID, encoding="utf-8")
    with pytest.raises(ValueError, match="declares season 2024"):
        load_season_rules(tmp_path)


@pytest.mark.parametrize(
    ("year", "era"),
    [
        (2016, None),
        (2017, RegulationEra.ERA_2017_2021),
        (2021, RegulationEra.ERA_2017_2021),
        (2022, RegulationEra.ERA_2022_2025),
        (2025, RegulationEra.ERA_2022_2025),
        (2026, RegulationEra.ERA_2026),
    ],
)
def test_era_for_year(year: int, era: RegulationEra | None) -> None:
    assert era_for_year(year) is era
