"""The record and correction of a ghost's numbers (Milestone 32)."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from apex.ghost.run import simulate_ghost
from apex.ghost.scenario import (
    AS_KNOWN_THEN,
    HINDSIGHT,
    WORLDS,
    RivalMove,
    check_size,
)
from apex.ghost.trust import (
    corrected_finish,
    range_record,
    rival_record,
    track_record,
    trust_part,
)
from apex.models.finish_range import FinishRange, place_quantiles
from tests.unit.ghost.test_interventions import race_world, real_stops, scenario
from tests.unit.ghost.test_run import no_stored_race

__all__ = ["no_stored_race", "real_stops"]  # fixtures used here too

MODEL = FinishRange((0.4859, 1.0056, -1.4542, 0.8186), (AS_KNOWN_THEN,), (2024, 2025), 1)
NEUTRAL = FinishRange((0.0, 0.0, -50.0, 0.0), (AS_KNOWN_THEN,), (2024,), 1)


def rival(chance: float, spread: float = 4.0, kind: str = "undercut") -> dict[str, Any]:
    return {"kind": kind, "p_ahead": 0.5, "keeps_plan": {"p_ahead": chance, "gap_s_sd": spread}}


def test_the_record_adds_up() -> None:
    found = track_record()
    assert set(found["worlds"]) == set(WORLDS)
    for world in found["worlds"].values():
        bands = [*world["range"], *world.get("undercut", [])]
        for band in bands:
            assert band["cases"] == sum(s["cases"] for s in band["by_season"].values())
        assert (world["range"][0]["from"], world["range"][-1]["to"]) == (0, 1)
    sure = found["worlds"][HINDSIGHT]["near_certain"]
    top = found["worlds"][HINDSIGHT]["undercut"][-1]
    assert sure["cases"] + sure["others"]["cases"] == top["cases"]


def test_each_number_meets_its_own_band() -> None:
    early, late = range_record(HINDSIGHT, 5, 50), range_record(HINDSIGHT, 48, 50)
    assert early is not None
    assert late is not None
    assert (early["to"], late["from"]) == (0.3, 0.7)
    top = rival_record(HINDSIGHT, rival(1.0))
    assert top is not None
    assert (top["from"], top["if_rival_keeps_plan"]) == (0.8, True)
    known = rival_record(AS_KNOWN_THEN, rival(1.0))
    assert known is not None
    assert (known["chance"], known["from"]) == (0.5, 0.4), "the reply-weighted chance"
    assert rival_record(HINDSIGHT, rival(0.9, kind="overcut")) is None
    assert rival_record("rivals_react", rival(0.9)) is None


def test_a_gap_without_spread_is_not_to_be_relied_on() -> None:
    sure = trust_part(HINDSIGHT, 20, 50, rival(1.0, spread=0.2))
    assert any(t.startswith("Do not rely on this chance") for t in sure["text"])
    usual = trust_part(HINDSIGHT, 20, 50, rival(1.0))
    assert any("really ahead" in t for t in usual["text"])
    unchecked = trust_part("rivals_react", 20, 50, rival(1.0))
    assert any("have not been checked" in t for t in unchecked["text"])
    few = trust_part(AS_KNOWN_THEN, 20, 50, {**rival(1.0), "p_ahead": 0.9})
    assert any("too few" in t for t in few["text"])
    assert all("cannot be checked" in t["text"][-1] for t in (sure, usual, unchecked, few))


def test_the_correction_is_a_distribution_and_can_be_neutral() -> None:
    counts = np.array([0, 700, 300, 0, 0])
    assert NEUTRAL.apply(counts, 0.3) == pytest.approx(counts / 1000)
    late = MODEL.apply(counts, 0.2)
    assert late.sum() == pytest.approx(1)
    assert (late > 0).all(), "a place never simulated is not impossible"
    assert place_quantiles(np.array([0.05, 0.5, 0.4, 0.05])) == {
        "p10": 2,
        "median": 2,
        "p90": 3,
    }
    with pytest.raises(ValueError, match="counts"):
        MODEL.apply(np.zeros(4), 0.5)


def test_only_the_adopted_world_is_corrected() -> None:
    counts = np.array([10, 80, 10])
    assert corrected_finish(MODEL, HINDSIGHT, counts, 0.5) is None
    assert corrected_finish(None, AS_KNOWN_THEN, counts, 0.5) is None
    assert corrected_finish(MODEL, AS_KNOWN_THEN, counts, 0.5) is not None


def test_a_correction_changes_no_simulated_number() -> None:
    world = race_world(AS_KNOWN_THEN)
    asked = scenario(rival=RivalMove("d1", "undercut", laps=2))
    race = SimpleNamespace(**vars(world.race))
    race.finish_range = MODEL
    plain = simulate_ghost(world, asked).result
    corrected = simulate_ghost(replace(world, race=race), asked).result  # type: ignore[arg-type]
    more, less = corrected.pop("trust"), plain.pop("trust")
    assert json.dumps(plain, sort_keys=True) == json.dumps(corrected, sort_keys=True)
    assert "corrected_finish" not in less
    assert sum(more["corrected_finish"]["ghost"]["distribution"]) == pytest.approx(1, abs=1e-3)
    json.dumps(more, allow_nan=False)


def test_a_ghost_too_large_for_the_memory_is_refused() -> None:
    check_size(1000, 20, 78)
    with pytest.raises(ValueError, match="at most 10100 fit"):
        check_size(20_000, 20, 57)
