"""Calibration from history and assembly of a :class:`RaceSetup` from the models.

:func:`calibrate` turns past races into the simulator's fixed quantities (decision
S4): the race-lap to pole ratio, lap 1's length and gaps, lap-time noise, safety
car and VSC durations, the retirement rate and the most common strategy at each
circuit. :func:`build_setup` then combines one weekend's practice priors with the
pit-loss, safety-car, overtaking and start models. Only the models' interfaces
are used, so any model honouring them can be swapped in.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import polars as pl

from apex.models.protocols import (
    HazardQuery,
    PitLossPredictor,
    SafetyCarPredictor,
    StartPredictor,
    WeekendPriors,
)
from apex.simulation.engine import CarSetup, RaceSetup, Stint

DRY = ("soft", "medium", "hard")
Z80 = 1.2816


@dataclass
class Calibration:
    """Quantities the simulator takes from past races (see :func:`calibrate`)."""

    base_ratio: float
    lap1_ratio: float
    lap_noise_s: float
    ref_age: float
    ref_lap: float
    lap1_gaps_s: list[float]
    sc_durations: list[int]
    vsc_durations: list[int]
    retire_per_lap: float
    race_laps: dict[str, int]
    strategies: dict[str, list[tuple[float, str]]]
    default_strategy: list[tuple[float, str]]
    stop_sd_fraction: float = 0.08
    sc_lap_factor: float = 1.35
    vsc_lap_factor: float = 1.30
    any_neutral_rate: float = 0.6
    races: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialisable form."""
        return {
            "base_ratio": self.base_ratio,
            "lap1_ratio": self.lap1_ratio,
            "lap_noise_s": self.lap_noise_s,
            "ref_age": self.ref_age,
            "ref_lap": self.ref_lap,
            "lap1_gaps_s": self.lap1_gaps_s,
            "sc_durations": self.sc_durations,
            "vsc_durations": self.vsc_durations,
            "retire_per_lap": self.retire_per_lap,
            "race_laps": self.race_laps,
            "strategies": {k: [list(s) for s in v] for k, v in self.strategies.items()},
            "default_strategy": [list(s) for s in self.default_strategy],
            "stop_sd_fraction": self.stop_sd_fraction,
            "sc_lap_factor": self.sc_lap_factor,
            "vsc_lap_factor": self.vsc_lap_factor,
            "any_neutral_rate": self.any_neutral_rate,
            "races": self.races,
        }


def _pattern(
    plan: pl.DataFrame, race_laps: int
) -> tuple[tuple[str, ...], tuple[float, ...]] | None:
    """Compound sequence and stop laps (fraction of distance) of one driver's race."""
    compounds = plan["compound"].to_list()
    if any(c not in DRY for c in compounds):
        return None
    laps = plan["lap"].to_list()[1:]
    return tuple(compounds), tuple(lap / race_laps for lap in laps)


def common_strategies(
    strategies: pl.DataFrame, results: pl.DataFrame
) -> tuple[dict[str, list[tuple[float, str]]], list[tuple[float, str]], float]:
    """Most common dry plan per circuit among finishers (and over all circuits).

    Returns plans as ``(fraction of distance at which to stop, compound)`` pairs,
    the first with fraction 0 (the start); stop fractions are the medians over
    the drivers who used that compound sequence. The third value is the standard
    deviation of those drivers' stop fractions around the median (pooled over
    circuits and stops): how far a real stop strays from the modal plan.
    """
    finishers = results.filter(~pl.col("dnf") & pl.col("position").is_not_null())
    joined = strategies.join(
        finishers.select("event_id", "driver_id", "circuit_id", "race_laps"),
        on=["event_id", "driver_id"],
    )
    by_circuit: dict[str, list[tuple[tuple[str, ...], tuple[float, ...]]]] = {}
    every: list[tuple[tuple[str, ...], tuple[float, ...]]] = []
    for (_, _, circuit), plan in joined.sort("stop").group_by(
        "event_id", "driver_id", "circuit_id", maintain_order=True
    ):
        found = _pattern(plan, int(plan["race_laps"][0]))
        if found is not None and len(found[0]) >= 2:
            by_circuit.setdefault(str(circuit), []).append(found)
            every.append(found)

    def modal(items: list[tuple[tuple[str, ...], tuple[float, ...]]]) -> list[tuple[float, str]]:
        sequence, _ = Counter(s for s, _ in items).most_common(1)[0]
        fractions = np.median(np.array([f for s, f in items if s == sequence]), axis=0)
        return [(0.0, sequence[0])] + [
            (float(f), c) for f, c in zip(np.atleast_1d(fractions), sequence[1:], strict=True)
        ]

    plans = {circuit: modal(items) for circuit, items in by_circuit.items() if items}
    deviations = []
    for circuit, items in by_circuit.items():
        sequence = tuple(c for _, c in plans[circuit])
        same = np.array([f for s, f in items if s == sequence])
        if same.shape[0] >= 3:
            deviations.extend((same - np.median(same, axis=0)).ravel().tolist())
    spread = float(np.sqrt(np.mean(np.square(deviations)))) if deviations else 0.08
    default = modal(every) if every else [(0.0, "medium"), (0.45, "hard")]
    return plans, default, spread


def calibrate(
    race_laps: pl.DataFrame,
    all_race_laps: pl.DataFrame,
    grids: pl.DataFrame,
    lap1: pl.DataFrame,
    periods: pl.DataFrame,
    results: pl.DataFrame,
    strategies: pl.DataFrame,
) -> Calibration:
    """Fixed simulator quantities from training races.

    Args:
        race_laps: Clean race laps (:func:`apex.models.practice_data.race_clean_laps`).
        all_race_laps: Every timed race lap (lap 1 included) of the same races.
        grids: Starting grids (``pole_s``).
        lap1: Order and gaps after lap 1.
        periods: :func:`apex.models.race_data.neutral_periods`.
        results: Classified results (retirements, race distance).
        strategies: Actual strategies.
    """
    medians = race_laps.group_by("event_id").agg(median=pl.col("y").median())
    poles = grids.group_by("event_id").agg(pl.col("pole_s").first())
    ratio = medians.join(poles, on="event_id")
    base_ratio = float(np.median((ratio["median"] / ratio["pole_s"]).to_numpy()))
    leader1 = (
        all_race_laps.filter(pl.col("lap") == 1)
        .group_by("event_id")
        .agg(lap1=pl.col("y").min())
        .join(medians, on="event_id")
    )
    lap1_ratio = float(np.median((leader1["lap1"] / leader1["median"]).to_numpy()))
    diffs = (
        race_laps.sort("lap")
        .with_columns(d=pl.col("y").diff().over("event_id", "driver_id", "stint_number"))
        .drop_nulls("d")["d"]
        .to_numpy()
    )
    mad = float(np.median(np.abs(diffs - np.median(diffs))))
    noise = 1.4826 * mad / np.sqrt(2.0)
    gaps = (
        lap1.drop_nulls("lap1_gap_s")
        .group_by("lap1_position")
        .agg(pl.col("lap1_gap_s").median())
        .sort("lap1_position")
    )
    gap_values = np.maximum.accumulate(np.nan_to_num(gaps["lap1_gap_s"].to_numpy()))
    plans, default, stop_sd = common_strategies(strategies, results)
    sc_factor, vsc_factor = _neutral_factors(all_race_laps, periods, medians)
    races_with = periods.filter(pl.col("event").is_in(["SC", "VSC"]))["session_id"].n_unique()
    distance = results.group_by("circuit_id").agg(pl.col("race_laps").median())
    return Calibration(
        base_ratio=base_ratio,
        lap1_ratio=lap1_ratio,
        lap_noise_s=float(noise),
        ref_age=float(np.median(race_laps["tyre_age"].to_numpy())),
        ref_lap=float(np.median(race_laps["lap"].to_numpy())),
        lap1_gaps_s=[float(g) for g in gap_values],
        sc_durations=[int(n) for n in periods.filter(pl.col("event") == "SC")["laps"].to_list()],
        vsc_durations=[int(n) for n in periods.filter(pl.col("event") == "VSC")["laps"].to_list()],
        retire_per_lap=_retire_per_lap(results),
        race_laps={str(c): int(n) for c, n in distance.iter_rows()},
        strategies=plans,
        default_strategy=default,
        stop_sd_fraction=stop_sd,
        sc_lap_factor=sc_factor,
        vsc_lap_factor=vsc_factor,
        any_neutral_rate=races_with / max(medians.height, 1),
        races=int(medians.height),
    )


def _neutral_factors(
    all_race_laps: pl.DataFrame, periods: pl.DataFrame, medians: pl.DataFrame
) -> tuple[float, float]:
    """Field-median lap time on neutralised laps over the race's clean median, per kind."""
    rows = [
        {"event_id": sid[:7], "lap": lap + k, "event": kind}
        for sid, lap, kind, n in periods.select("session_id", "lap", "event", "laps").iter_rows()
        for k in range(1, n + 1)
    ]
    if not rows:
        return 1.35, 1.30
    neutral = pl.DataFrame(rows).unique(["event_id", "lap"])
    field = all_race_laps.group_by("event_id", "lap").agg(field=pl.col("y").median())
    ratio = (
        neutral.join(field, on=["event_id", "lap"])
        .join(medians, on="event_id")
        .with_columns(r=pl.col("field") / pl.col("median"))
    )
    out = []
    for kind, default in (("SC", 1.35), ("VSC", 1.30)):
        values = ratio.filter(pl.col("event") == kind)["r"].to_numpy()
        out.append(float(np.median(values)) if values.size else default)
    return out[0], out[1]


def _retire_per_lap(results: pl.DataFrame) -> float:
    dnf = results.filter(pl.col("dnf") & (pl.col("laps").fill_null(0) > 0)).height
    car_laps = float(results["laps"].fill_null(0).clip(1, None).sum())
    return dnf / car_laps if car_laps else 0.0


def plan_for(fractions: Sequence[tuple[float, str]], laps: int) -> tuple[Stint, ...]:
    """A plan of stop fractions as stints of a ``laps``-lap race."""
    out = [Stint(0, fractions[0][1])]
    for fraction, compound in fractions[1:]:
        lap = int(np.clip(round(fraction * laps), out[-1].lap + 1, laps - 1))
        out.append(Stint(lap, compound))
    return tuple(out)


GRADUAL_CLOSING = (1.40, 0.45, 0.27, 0.36, 0.0)
"""Share of the gap beyond the settled one left after safety-car laps 1 to 5, measured on
the real gaps of 2023-2024 (Milestone 33, ``docs/models/simulation.md``)."""
NEW_SET_AGE = 1.0
"""What new setups use (:attr:`RaceSetup.new_set_age`). 0.0 matches the lap data, but advice with
it lost points in replays, so it stays off (Milestones 35 and 37, docs/models/simulation.md)."""
SC_CLOSING: tuple[float, ...] = ()
"""What new setups use (:attr:`RaceSetup.sc_closing`). Empty: closed up at once. The gradual
shares were better almost everywhere but missed one frozen target (decision S8)."""
NEUTRAL_FIRST = True
"""Whether rivals react to a safety car or VSC on the very lap it comes out when a simulation
starts there (:attr:`RaceState.neutral_first`). On since Milestone 40 (decision S11)."""


def hazard_arrays(
    model: SafetyCarPredictor, circuit_id: str, laps: int
) -> tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]:
    """Per-lap deployment probability (green, just after a restart) and SC share."""
    green, restart, share = [0.0], [0.0], [0.0]
    for lap in range(1, laps + 1):
        g = model.deployment(HazardQuery(circuit_id, lap, laps))
        r = model.deployment(HazardQuery(circuit_id, lap, laps, laps_since_neutral=1))
        green.append(g.any)
        restart.append(r.any)
        share.append(g.safety_car / g.any if g.any > 0 else 0.5)
    return tuple(green), tuple(restart), tuple(share)


def build_setup(
    priors: WeekendPriors,
    grid: Mapping[str, int],
    form_rank: Mapping[str, float],
    strategies: Mapping[str, tuple[Stint, ...]],
    laps: int,
    pole_s: float,
    calibration: Calibration,
    pit: PitLossPredictor,
    hazard: SafetyCarPredictor,
    pass_curve: Any,
    start: StartPredictor,
    fuel_s: float,
) -> RaceSetup:
    """One race's setup. Cars are those with a grid slot and a strategy."""
    base = pole_s * calibration.base_ratio
    pace = {d.driver_id: d for d in priors.drivers}
    cars = []
    for driver, slot in sorted(grid.items(), key=lambda kv: kv[1]):
        if driver not in strategies:
            continue
        prior = pace.get(driver)
        estimate = prior.pace_pct.estimate if prior else 0.0
        sd = (prior.pace_pct.high_80 - prior.pace_pct.low_80) / (2 * Z80) if prior else 0.5
        cars.append(
            CarSetup(
                driver_id=driver,
                grid=int(slot),
                pace_pct=float(estimate),
                pace_sd_pct=float(sd),
                form_rank=float(form_rank.get(driver, slot)),
                strategy=strategies[driver],
            )
        )
    green = pit.pit_loss(priors.circuit_id, neutralised=False)
    neutral = pit.pit_loss(priors.circuit_id, neutralised=True, kind="safety_car")
    vsc = pit.pit_loss(priors.circuit_id, neutralised=True, kind="vsc")
    low, high = green.intervals.get(0.8, (green.mean_s - 2.0, green.mean_s + 5.0))
    compounds = {c.compound: c for c in priors.compounds}
    h_green, h_restart, share = hazard_arrays(hazard, priors.circuit_id, laps)
    return RaceSetup(
        event_id=priors.event_id,
        circuit_id=priors.circuit_id,
        laps=laps,
        base_lap_s=base,
        lap1_s=base * calibration.lap1_ratio,
        cars=tuple(cars),
        compound_offset={c: p.offset_s for c, p in compounds.items()},
        wear={c: p.wear.estimate for c, p in compounds.items()},
        wear_sd={c: (p.wear.high_80 - p.wear.low_80) / (2 * Z80) for c, p in compounds.items()},
        fuel_s=fuel_s,
        ref_age=calibration.ref_age,
        ref_lap=calibration.ref_lap,
        lap_noise_s=calibration.lap_noise_s,
        pit_loss_s=green.mean_s,
        pit_low_s=low,
        pit_high_s=high,
        pit_neutral_factor=neutral.mean_s / green.mean_s if green.mean_s > 0 else 0.7,
        pit_vsc_factor=vsc.mean_s / green.mean_s if green.mean_s > 0 else None,
        hazard_green=h_green,
        hazard_restart=h_restart,
        sc_share=share,
        sc_durations=tuple(calibration.sc_durations),
        vsc_durations=tuple(calibration.vsc_durations),
        pass_curve=pass_curve,
        start=start,
        lap1_gaps_s=tuple(calibration.lap1_gaps_s),
        retire_per_lap=calibration.retire_per_lap,
        sc_lap_factor=calibration.sc_lap_factor,
        vsc_lap_factor=calibration.vsc_lap_factor,
        sc_closing=SC_CLOSING,
        new_set_age=NEW_SET_AGE,
    )


__all__ = [
    "GRADUAL_CLOSING",
    "NEW_SET_AGE",
    "SC_CLOSING",
    "Calibration",
    "build_setup",
    "calibrate",
    "common_strategies",
    "hazard_arrays",
    "plan_for",
]
