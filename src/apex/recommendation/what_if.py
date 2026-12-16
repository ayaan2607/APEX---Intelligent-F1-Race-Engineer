"""What if our car had stopped differently (decision R7).

The plan asked about is simulated from the same race state, with the same random numbers,
as the recommended one. Both results are HYPOTHETICAL: neither race was run.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise

from apex.features.feed import RaceFeed
from apex.recommendation.adviser import Adviser, NoAdviceError
from apex.simulation.snapshot import RaceSnapshot
from apex.strategy.decision_runs import policy_setup
from apex.strategy.optimiser import COMPOUNDS, Optimiser, PlanOption

LABEL = "HYPOTHETICAL"
Plan = tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class WhatIf:
    """Two simulated futures of one car.

    Attributes:
        asked: The plan asked about.
        recommended: The best plan found.
        breaks_rule: The plan asked about never uses a second dry compound.
    """

    driver_id: str
    lap: int
    asked: PlanOption
    recommended: PlanOption
    breaks_rule: bool
    label: str = LABEL


def parse_plan(text: str) -> Plan:
    """Parse ``25:hard,41:soft``; ``none`` means no further stop.

    Raises:
        ValueError: when the text is not a plan.
    """
    if text.strip().lower() == "none":
        return ()
    out = []
    for part in text.split(","):
        lap, _, compound = part.strip().lower().partition(":")
        if not lap.isdigit() or compound not in COMPOUNDS:
            raise ValueError(f"not a stop: {part!r} (use LAP:COMPOUND, e.g. 25:hard)")
        out.append((int(lap), compound))
    return tuple(out)


def check_plan(plan: Plan, snapshot: RaceSnapshot) -> None:
    """Refuse a plan that cannot be driven from here.

    Raises:
        ValueError: with the reason.
    """
    laps = [lap for lap, _ in plan]
    if len(laps) > 2:
        raise ValueError("at most two further stops are simulated")
    if any(not snapshot.lap < lap < snapshot.total_laps for lap in laps):
        raise ValueError(f"stops must be on laps {snapshot.lap + 1} to {snapshot.total_laps - 1}")
    if any(b <= a for a, b in pairwise(laps)):
        raise ValueError("stops must be in order")


def what_if(
    adviser: Adviser,
    feed: RaceFeed,
    driver_id: str,
    plan: Sequence[tuple[int, str]],
    now: datetime,
) -> WhatIf:
    """Simulate ``plan`` next to the recommended one.

    Raises:
        NoAdviceError: when the race state is not covered.
        ValueError: when the plan cannot be driven.
    """
    picture = adviser.picture(feed, driver_id, now)
    snapshot = picture.snapshot
    car = snapshot.car(driver_id)
    if car.in_pit:
        raise NoAdviceError(f"{driver_id} is in the pit lane")
    asked = tuple(plan)
    check_plan(asked, snapshot)
    setup = policy_setup(adviser.decisions, snapshot, picture.pace_laps, driver_id)
    optimiser = Optimiser(setup, driver_id, adviser.team_config.optimiser)
    best = optimiser.decide(car.compound_rule_met, sensitivity=False).chosen.plan
    plans = [best] if best == asked else [best, asked]
    found = {o.plan: o for o in optimiser.options(plans)}
    fitted = {car.compound, *(compound for _, compound in asked)}
    return WhatIf(
        driver_id=driver_id,
        lap=snapshot.lap,
        asked=found[asked],
        recommended=found[best],
        breaks_rule=not car.compound_rule_met and len(fitted) < 2,
    )


__all__ = ["LABEL", "WhatIf", "check_plan", "parse_plan", "what_if"]
