"""Several ghosts from one moment, side by side (Milestone 31).

Every ghost compared branches from the same race, lap and car, in the same world, with the
same iterations and seed, so each simulated race is the same race for every plan: the
comparison is draw by draw. Each plan gives exactly the numbers of its own calculation.

Robustness repeats the comparison under the optimiser's changed assumptions
(:func:`apex.strategy.optimiser.perturbations`): pit loss, tyre wear, the car's pace and
overtaking, each up and down, and safety cars when they are drawn. The ranking is robust
when no changed assumption makes another plan better by more than two standard errors.
The rival keeps its own plan in these runs (its reply is not weighted).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import numpy as np

from apex.ghost.run import LABEL, GhostRun, ghost_positions, simulate_ghost
from apex.ghost.scenario import Scenario
from apex.ghost.world import World
from apex.strategy.optimiser import perturbations, points_of

MAX_COMPARED = 4
ROBUST_ITERATIONS = 300
TIE_Z = 2.0
SAFETY_CAR_CASES = ("no further safety car", "safety car twice as likely")


def check_comparable(scenarios: Sequence[Scenario]) -> None:
    """Raises ValueError unless the scenarios can be compared draw by draw."""
    if not 2 <= len(scenarios) <= MAX_COMPARED:
        raise ValueError(f"compare 2 to {MAX_COMPARED} ghosts")
    first = scenarios[0]
    for s in scenarios[1:]:
        for name in ("event_id", "lap", "driver_id", "world", "iterations", "seed"):
            if getattr(s, name) != getattr(first, name):
                raise ValueError(
                    f"ghosts compared must share the race, lap, car, world, iterations and seed;"
                    f" {name} differs"
                )


def _pairwise(positions: list[np.ndarray]) -> list[list[float | None]]:
    """P(plan i finishes ahead of plan j) in the same simulated race."""
    out: list[list[float | None]] = []
    for a in positions:
        out.append([None if a is b else round(float(np.mean(a < b)), 4) for b in positions])
    return out


def _p_best(positions: list[np.ndarray]) -> list[float]:
    """Share of simulated races in which each plan gives the best place (ties shared)."""
    stack = np.vstack(positions)
    best = stack == stack.min(axis=0)
    share = best / best.sum(axis=0)
    return [round(float(v), 4) for v in share.mean(axis=1)]


def robustness(
    world: World, runs: Sequence[GhostRun], chosen: int, iterations: int = ROBUST_ITERATIONS
) -> dict[str, Any]:
    """Does the best plan stay best under each changed assumption?"""
    k = [c.driver_id for c in world.setup.cars].index(world.driver_id)
    drawn = world.setup.neutral_schedule is None
    cases = []
    for name, change in perturbations(k).items():
        if name in SAFETY_CAR_CASES and not drawn:
            continue
        changed = replace(world, setup=change(world.setup))
        points = [
            points_of(ghost_positions(changed, r.scenario, r.checked.plan, iterations))
            for r in runs
        ]
        means = [float(p.mean()) for p in points]
        best = int(np.argmax(means))
        difference = points[best] - points[chosen]
        se = float(difference.std() / np.sqrt(difference.size)) if difference.size > 1 else 0.0
        regret = means[best] - means[chosen]
        cases.append(
            {
                "case": name,
                "best": best,
                "points_mean": [round(m, 3) for m in means],
                "regret_points": round(regret, 3),
                "changes_choice": bool(best != chosen and regret > TIE_Z * se),
            }
        )
    changed_by = [c["case"] for c in cases if c["changes_choice"]]
    notes = []
    if not drawn:
        notes.append("safety cars are the real ones here, so their cases are left out")
    return {
        "iterations": iterations,
        "robust": not changed_by,
        "changed_by": changed_by,
        "cases": cases,
        "notes": notes,
    }


def compare(world: World, scenarios: Sequence[Scenario], robust: bool = True) -> dict[str, Any]:
    """Every scenario simulated on the same draws, ranked by the car's expected points.

    Raises:
        ValueError: when they cannot be compared or one cannot be simulated.
    """
    check_comparable(scenarios)
    runs = [simulate_ghost(world, s) for s in scenarios]
    positions = [r.positions for r in runs if r.positions is not None]
    assert len(positions) == len(runs)
    points = [points_of(p) for p in positions]
    means = [float(p.mean()) for p in points]
    order = sorted(range(len(runs)), key=lambda i: -means[i])
    plans = []
    for i, run in enumerate(runs):
        finish = run.result["timelines"]["ghost"]["finish"]
        team = run.result.get("interventions", {}).get("team")
        plans.append(
            {
                "index": i,
                "name": run.scenario.name,
                "plan": run.result["timelines"]["ghost"]["plan"],
                "rank": order.index(i) + 1,
                "points_mean": round(means[i], 3),
                "position_mean": finish["position_mean"],
                "worst_10pct_points": finish["worst_10pct_points"],
                "p_finish": finish["p_finish"],
                "effect": run.result["effect"],
                "team_points": None if team is None else team["team_points_ghost"],
                "interventions": run.result.get("interventions"),
                "warnings": run.result["warnings"],
            }
        )
    out: dict[str, Any] = {
        "label": LABEL,
        "world": world.kind,
        "branch": runs[0].result["branch"],
        "iterations": scenarios[0].iterations,
        "seed": scenarios[0].seed,
        "baseline": runs[0].result["timelines"]["baseline"],
        "reality": runs[0].result["reality"],
        "plans": plans,
        "p_ahead_of": _pairwise(positions),
        "p_best": _p_best(positions),
        "best": order[0],
        "robustness": robustness(world, runs, order[0]) if robust else None,
        "notes": list(world.notes),
        "assumptions": list(runs[0].result["assumptions"]),
        "model_versions": runs[0].result["model_versions"],
        "ghost_version": runs[0].result["ghost_version"],
        "engine_version": runs[0].result["engine_version"],
    }
    return out


__all__ = ["MAX_COMPARED", "ROBUST_ITERATIONS", "check_comparable", "compare", "robustness"]
