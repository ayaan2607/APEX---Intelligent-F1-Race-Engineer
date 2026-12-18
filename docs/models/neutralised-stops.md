# Stops under a safety car or VSC (Milestone 22)

> **Correction, 2026-12-18.** Cause 1 below is not well supported. The 0.95 share of 2026 comes
> largely from stops whose loss cannot be measured reliably; on those that can, it is 0.71. See
> [`neutral-share.md`](neutral-share.md), section 4. The text below is kept as written.

Decisions N4–N6. In races 12–23 of 2026 the planner's advice lost 0.07 points per decision to
the circuit's usual plan, after +0.81 on races 1–11 (see [`season-check.md`](season-check.md)).
This page finds the cause, fixes it and measures the fix.

## 1. Diagnosis (races 12–23 of 2026, old planner)

Advice minus the usual plan, simulated points, summed over decisions:

| Decisions | Number | Sum | Mean |
|---|---|---|---|
| At the start of an SC or VSC, rule met, usual plan stops no more | 50 | −82.1 | −1.64 |
| The same on races 1–11 | 40 | −4.6 | −0.11 |
| Usual plan stops no more though the car still needs a second compound | 16 | −31.3 | −1.96 |
| The same on races 1–11 | 0 | | |
| Every other decision | 151 | +89.1 | +0.59 |

**Cause 1: a stop under a neutralisation is assumed too cheap.** The planner uses one factor,
0.73 of a green stop's loss, for a safety car and a VSC alike. Measured (median stop loss over the
circuit's green estimate, `pit_loss` v1):

| Season | Safety car | VSC |
|---|---|---|
| 2023 | 0.60 (47 stops) | 0.81 (19) |
| 2024 | 0.85 (35) | 0.93 (25) |
| 2025 | 0.56 (50) | 0.78 (16) |
| 2026 | 0.95 (59) | 0.84 (89) |

In 2026 a neutralised stop cost a median 21.6 s against 16.5 s expected; green stops 23.7 s
against 22.6 s. The cost of a stop under a safety car changes from season to season.

**Cause 2: the yardstick could break the rules.** The usual plan of a car that has stopped
already but still needs a second dry compound could end without another stop. The simulator
enforces the rule only for rivals, so that plan was scored as legal and fast.

Rivals' stops being fixed in the replay world (a known limit) was not examined.

## 2. Frozen rules

Written 2026-12-18, before any variant below was scored.

**Pit-loss variants.** `pit_loss` (one factor, as now) and `pit_loss_split` (a factor each for
safety car and VSC, from stops of 2023 on, whose type the lap features record; a type without
stops falls back to the one factor). Each with the ways of the season check: `old`, `refit`,
`weighted_3`, `weighted_10`, `shifted`.

**Design** on 2023 and 2024 only (`apex season models`, races predicted in order from the races
before them): the rule of the season check chooses the variant and the way. A more complex choice
(split over one factor; then the ways in their order) must be at least 0.5 % better in mean loss
and better in more than half of the races.

**Yardstick fix.** A car that still needs a second dry compound and has no later stop left in the
usual plan stops at the plan's last stop lap (or 3 laps on, if that has passed) for a dry
compound it has not used. Applied to both planners, and reported separately.

**Final score, run once:** 2025 (all races, models from 2023–2024) and 2026 races 12–23 (models
from 2023–2025), old against new planner, where the new one differs only in its pit-loss model.
2026 races 12–23 were seen in section 1: that part is not an unseen test.

**Registered** only if, on both seasons, mean pit-loss error is not higher than the old model's
and the new planner is no worse: position forecasts during the race at most 1 % worse and advice
at most 0.05 points lower. Otherwise nothing changes. Nothing else changes after the result.

**Targets** (approved 2026-12-18): pit-loss error on 2026 below the old model's 8.83 s and the
global value's 9.15 s, with 80 % ranges holding 75–85 %; advice under SC or VSC no worse than the
usual plan; advice overall not worse than now by more than 0.05 points on 2025 and 2026.

## 3. Design result (2023 and 2024)

Races predicted in order from the races before them, mean error per race (s), 80 % ranges:

| Season | Races | One factor, `old` | Split, `old` | Split better / tied / worse |
|---|---|---|---|---|
| 2023 | 16 | 8.012 (89.5 %) | 8.012 (89.5 %) | 0 / 16 / 0 |
| 2024 | 24 | 4.489 (77.8 %) | 4.408 (78.0 %) | 6 / 15 / 3 |
| Both | 40 | 5.899 | 5.850 (−0.8 %) | 6 / 31 / 3 |

For both variants, `old` beat `refit`, `weighted_3`, `weighted_10` and `shifted` in both seasons.
2023 cannot separate the variants: no earlier season records the kind of a neutralisation, so
the split model falls back to the one factor. Races 1–6 of 2023 have no stops in the data. Tied
races are those without a neutralised stop.

**Under the frozen rule the split model is not chosen.** It is 0.8 % better in mean loss, but
better in only 6 of 40 races, short of more than half. The rule did not allow for ties. It is
reported as written, not changed after the result.

## 4. Final score (run once, 2026-12-18)

The pit-loss model is unchanged, so the planner is too (its points per decision on 2026 races
12–23 are those of Milestone 21: 8.158 old, 8.204 adapted). What changed is the yardstick, the
usual plan, which now meets the two-compound rule. Advice minus the usual plan, simulated points
per decision:

| Run | Decisions | Under SC or VSC | Scheduled | All |
|---|---|---|---|---|
| 2026 races 12–23, old, usual plan as before (Milestone 21) | 217 | −0.897 (76) | +0.310 (141) | −0.112 |
| 2026 races 12–23, old, usual plan meets the rule | 217 | −0.870 (76) | +0.407 (141) | −0.040 |
| 2026 races 12–23, adapted, usual plan meets the rule | 217 | −0.743 (76) | +0.411 (141) | +0.007 |
| 2025, models from 2023–2024, usual plan meets the rule | 406 | +1.447 (72) | +1.583 (334) | +1.558 |

2026 races 12–23 were seen in the diagnosis: not an unseen test. 2025 has the same planner in
both arms (difference 0.000).

| Target | Result |
|---|---|
| Pit-loss error on 2026 below 8.83 s and 9.15 s, 80 % ranges 75–85 % | **Missed**: no new model passed the design rule; the old one stays (8.83 s, 61.4 %) |
| Advice under SC or VSC no worse than the usual plan | **Missed** on 2026 (−0.87 points per decision); met on 2025 (+1.45) |
| Advice overall no worse than now by more than 0.05 points | **Met**: the planner is unchanged |

**What this means.** The fairer yardstick explains a small part of the 2026 loss (−0.11 to
−0.04 points per decision); the rest is cause 1, a stop under a 2026 safety car costing about
0.95 of a green stop where the planner assumes 0.73. The design seasons could not show this:
their safety-car stops cost 0.60 and 0.85, and tied races decided the rule. Nothing is
registered. Left for later: a check that changes the neutralised factor when a season's stops
drift from it (the drift warning already flags pit loss), with a rule that counts only races with
neutralised stops.
