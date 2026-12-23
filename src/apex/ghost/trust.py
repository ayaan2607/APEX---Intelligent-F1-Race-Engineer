"""How far a ghost's numbers can be trusted: its record on real races (Milestone 32).

The record counts what the simulator said against what happened in past races
(``track_record.json``, built by ``data/reports/m32/track_record.py`` and described in
``docs/models/ghost.md``). Only two things can be checked against reality: where a car
finished with its real stops, and whether a car that really stopped first was ahead once both
had stopped. The gain of a ghost over Baseline never can, so nothing here corrects it.
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any

import numpy as np

from apex.ghost.scenario import REAL, UNDERCUT, WORLD_SETTINGS
from apex.models.finish_range import FinishRange, place_quantiles

FEW_CASES = 20
"""Below this many cases a share is shown as too few to judge."""
UNCHECKED = "the gain of the ghost over the baseline cannot be checked against reality"


@lru_cache(maxsize=1)
def track_record() -> dict[str, Any]:
    """The counts, by world."""
    text = files("apex.ghost").joinpath("track_record.json").read_text(encoding="utf-8")
    found: dict[str, Any] = json.loads(text)
    return found


def _band(bands: list[dict[str, Any]], value: float) -> dict[str, Any] | None:
    """The band holding ``value``; the last one includes its upper end."""
    for i, band in enumerate(bands):
        if band["from"] <= value < band["to"] or (i == len(bands) - 1 and value == band["to"]):
            return band
    return None


def range_record(world: str, lap: int, total_laps: int) -> dict[str, Any] | None:
    """How often the real finish was inside the 80 % range from about this distance."""
    bands = track_record()["worlds"].get(world, {}).get("range", [])
    return _band(bands, lap / total_laps)


def rival_record(world: str, rival: dict[str, Any] | None) -> dict[str, Any] | None:
    """How often it happened when the ghost gave about this chance of being ahead of a rival.

    Only undercuts were checked. Where rivals make their real stops, so did the rivals of the
    cases: the record is then that of the chance without a reply.
    """
    if rival is None or rival["kind"] != UNDERCUT:
        return None
    keeps = WORLD_SETTINGS[world][0] == REAL
    chance = rival["keeps_plan"]["p_ahead"] if keeps else rival["p_ahead"]
    bands = track_record()["worlds"].get(world, {}).get("undercut", [])
    if chance is None:
        return None
    band = _band(bands, chance)
    if band is None:
        return None
    sure = track_record()["worlds"][world].get("near_certain")
    spread = rival["keeps_plan"]["gap_s_sd"]
    same = (
        sure is not None
        and chance >= sure["from"]
        and spread is not None
        and spread < sure["spread_below_s"]
    )
    return {
        **band,
        "chance": chance,
        "if_rival_keeps_plan": keeps,
        "near_certain": sure if same else None,
    }


def corrected_finish(
    model: FinishRange | None, world: str, counts: np.ndarray, share_left: float
) -> dict[str, Any] | None:
    """The corrected finishing distribution, in the worlds the correction was adopted for."""
    if model is None or world not in model.worlds:
        return None
    chances = model.apply(counts, share_left)
    return {
        "model": f"finish_range v{model.version}",
        "position": place_quantiles(chances),
        "distribution": [round(float(c), 4) for c in chances],
    }


def trust_part(
    world: str, lap: int, total_laps: int, rival: dict[str, Any] | None
) -> dict[str, Any]:
    """The part of a result that says how such numbers did before, with its ``text``."""
    found: dict[str, Any] = {
        "seasons": track_record()["seasons"],
        "range": range_record(world, lap, total_laps),
        "undercut": rival_record(world, rival),
        "unchecked": UNCHECKED,
    }
    found["text"] = trust_sentences(found, rival is not None)
    return found


def trust_sentences(trust: dict[str, Any], has_rival: bool) -> list[str]:
    """The record in words, for the page and the command line."""
    seasons = trust["seasons"]
    when = f"{seasons[0]}-{seasons[-1]}"
    out = []
    span = trust["range"]
    if span is None:
        out.append("The finishing ranges of this world have not been checked on real races.")
    else:
        out.append(
            f"From about this point of a race, the real finish was inside the simulator's 80 %"
            f" range {span['inside_80']:.0%} of the time ({span['cases']} cars, {when})."
        )
    if has_rival:
        chance = trust["undercut"]
        if chance is None:
            out.append("Chances against a rival have not been checked for this kind of ghost.")
        elif chance["cases"] < FEW_CASES:
            out.append(
                f"Only {chance['cases']} real undercuts were given {chance['from']:.0%} to"
                f" {chance['to']:.0%}: too few to judge this chance."
            )
        elif chance["near_certain"] is not None:
            sure = chance["near_certain"]
            out.append(
                f"Do not rely on this chance: the gap is almost the same in every simulated race,"
                f" as around a safety car. Such chances of {sure['from']:.0%} or more came true"
                f" {sure['happened']:.0%} of the time ({sure['cases']} real undercuts, {when})."
            )
        else:
            who = " (if the rival keeps its real stop)" if chance["if_rival_keeps_plan"] else ""
            out.append(
                f"When ghosts gave {chance['from']:.0%} to {chance['to']:.0%}{who}, the car was"
                f" really ahead {chance['happened']:.0%} of the time ({chance['cases']} real"
                f" undercuts, {when})."
            )
    out.append(trust["unchecked"][0].upper() + trust["unchecked"][1:] + ".")
    return out


__all__ = [
    "FEW_CASES",
    "UNCHECKED",
    "corrected_finish",
    "range_record",
    "rival_record",
    "track_record",
    "trust_part",
    "trust_sentences",
]
