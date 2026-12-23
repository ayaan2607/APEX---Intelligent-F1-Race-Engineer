"""What if our car had stopped differently (decision R7), on the ghost code (Milestone 31).

The plan asked about is simulated from the run's own race state, with the same random
numbers, as the recommended one (:func:`apex.ghost.run.from_state`): nothing after that
moment is read. Both results are HYPOTHETICAL: neither race was run. The plan is checked as
a ghost's (:func:`apex.ghost.scenario.check_plan`), with its warnings.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from apex.features.feed import RaceFeed
from apex.ghost.run import from_state
from apex.ghost.scenario import Plan, check_plan, parse_plan
from apex.recommendation.adviser import Adviser, NoAdviceError
from apex.strategy.decision_runs import policy_setup
from apex.strategy.optimiser import Optimiser, PlanOption

LABEL = "HYPOTHETICAL"
RULE_WARNING = "breaks the two-compound rule"


@dataclass(frozen=True)
class WhatIf:
    """Two simulated futures of one car.

    Attributes:
        asked: The plan asked about.
        recommended: The best plan found.
        breaks_rule: The plan asked about never uses a second dry compound.
        ghost: Both plans as ghost timelines, and the asked plan's effect against the
            recommended one in the same simulated races.
    """

    driver_id: str
    lap: int
    asked: PlanOption
    recommended: PlanOption
    breaks_rule: bool
    label: str = LABEL
    ghost: dict[str, Any] = field(default_factory=dict)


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
    checked = check_plan(tuple(plan), snapshot, driver_id)
    asked = checked.plan
    setup = policy_setup(adviser.decisions, snapshot, picture.pace_laps, driver_id)
    config = adviser.team_config.optimiser
    optimiser = Optimiser(setup, driver_id, config)
    best = optimiser.decide(car.compound_rule_met, sensitivity=False).chosen.plan
    plans = [best] if best == asked else [best, asked]
    found = {o.plan: o for o in optimiser.options(plans)}
    ghost = from_state(setup, snapshot, driver_id, best, asked, config)
    return WhatIf(
        driver_id=driver_id,
        lap=snapshot.lap,
        asked=found[asked],
        recommended=found[best],
        breaks_rule=any(w.startswith(RULE_WARNING) for w in checked.warnings),
        ghost=ghost,
    )


__all__ = ["LABEL", "RULE_WARNING", "Plan", "WhatIf", "parse_plan", "what_if"]
