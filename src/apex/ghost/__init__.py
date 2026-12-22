"""Ghost Simulation: what would have happened had one car stopped differently.

A ghost branches from a race at the end of one lap. Three timelines are kept apart:

* **Reality**, what happened, from the stored laps;
* **Baseline**, the simulator replaying the car's real stops from the branch point;
* **Ghost**, the simulator with the user's plan, on the same random draws as Baseline.

The effect of the decision is Ghost minus Baseline, never Ghost minus Reality: the
simulator's own error is not the decision's. Baseline against Reality shows that error.
Every simulated number is HYPOTHETICAL. See ``docs/models/ghost.md`` and the plan in
``docs/briefs/0001-ghost-simulation-plan.md``.
"""
