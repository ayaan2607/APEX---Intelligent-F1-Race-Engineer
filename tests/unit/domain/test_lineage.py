"""Team lineage configuration."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from apex.domain.lineage import parse_lineage

CONFIG = Path(__file__).resolve().parents[3] / "config" / "reference" / "team_lineage.toml"


def test_shipped_lineage_file_is_valid() -> None:
    lineage = parse_lineage(CONFIG.read_text(encoding="utf-8"))
    assert lineage.lineage_of("rb") == "toro_rosso"
    assert lineage.lineage_of("aston_martin") == "force_india"
    assert lineage.lineage_of("ferrari") is None


def test_uncited_source_is_rejected() -> None:
    text = '[[lineage]]\nlineage_id = "a"\nteam_ids = ["a", "b"]\nsources = ["missing"]\n'
    with pytest.raises(ValidationError, match="not defined"):
        parse_lineage(text)


def test_lineage_without_sources_is_rejected() -> None:
    text = '[[lineage]]\nlineage_id = "a"\nteam_ids = ["a"]\nsources = []\n'
    with pytest.raises(ValidationError):
        parse_lineage(text)


def test_team_in_two_lineages_is_rejected() -> None:
    text = (
        '[[lineage]]\nlineage_id = "a"\nteam_ids = ["a", "b"]\nsources = ["s"]\n'
        '[[lineage]]\nlineage_id = "c"\nteam_ids = ["c", "b"]\nsources = ["s"]\n'
        '[sources]\ns = "https://example.test"\n'
    )
    with pytest.raises(ValidationError, match="more than one"):
        parse_lineage(text)


def test_lineage_id_must_be_a_member() -> None:
    text = (
        '[[lineage]]\nlineage_id = "z"\nteam_ids = ["a"]\nsources = ["s"]\n'
        '[sources]\ns = "https://example.test"\n'
    )
    with pytest.raises(ValidationError, match="one of its team_ids"):
        parse_lineage(text)
