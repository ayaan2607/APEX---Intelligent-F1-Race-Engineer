# Model card: pit-decision optimiser and stop policy (Milestone 14, M05)

At the end of any dry lap, `apex.strategy.optimiser` recommends what one car should do
next: stop now, and for which tyre, or stay out until which lap. The stop policy
(`stop_policy` v4) says when the other cars are likely to stop. Decisions X1–X6 in the
architecture record the design.

**In short:** every target declared before the 2025 run was met. Forecasts from mid-race
beat the running order up to 60 % distance. The chosen plans beat the circuit's usual plan
by about 1.6 simulated points per decision. Against what the teams really did there is
**no evidence of an advantage**: the headline gain on 2025 comes from three races where the
replay is unrealistic, and without them it is −0.10 points (90 % interval −0.39 to +0.18).
All decision results are **hypothetical**: they are simulated, not observed.

## How a decision is made

1. **Race state:** order, gaps, tyres, stops and track status at the end of the lap. A
   car that has just entered the pits has its stop counted; its new tyre is assumed
   unless it is the team's own car.
2. **Candidate plans:** up to two more stops, all three dry compounds, the two-compound
   rule, and stints of at most 20 (soft), 42 (medium) and 55 (hard) laps.
3. **Pre-selection** by tyre time plus stop losses, always keeping "stop now" on each
   tyre.
4. **Simulation to the flag** with the same random draws for every plan: 16 plans × 100
   runs, then 6 × 400, then 4 × 2,000. Rivals follow the stop policy, so they react to
   safety cars and to being undercut.
5. **Objective:** expected points (25-18-15-12-10-8-6-4-2-1) minus 0.05 per place, so
   places outside the points still count. `--risk-weight` mixes in the mean of the worst
   20 % of outcomes; it is 0 by default. Plans within two standard errors are ties. A plan
   with more stops than the best one with fewer is chosen only if it is better by more than
   two standard errors (Milestone 36, below).
6. **Sensitivity:** the best three plans are compared again under ten changed
   assumptions (pit loss, tyre wear, own pace, safety cars, overtaking).

Only the next action is meant to be carried out. The decision is made again when the race
changes. A planned stop within 10 laps is brought forward if a new safety car comes out.

## Stop policy (`stop_policy` v4)

P(a car stops at the end of a lap), from its tyre and tyre age, stops made, whether the
two-compound rule is still open, race left, track status, and whether the car directly
behind has just stopped. A frequency table gives the tyre fitted. Log loss per car-lap:

| | CV 2023–2024 (37,240) | 2025 (23,037) |
|---|---|---|
| Average stop rate per track status | 0.1365 | 0.1195 |
| **Logistic, v4** (2025: 22,170 car-laps) | **0.1172** | **0.1020** |
| Logistic, v3 (2025: 22,170 car-laps) | 0.1174 | 0.1029 |
| Logistic, v2 | 0.1197 | 0.1058 |
| Logistic, v1 | 0.1226 | 0.1089 |

It ranks car-laps better than the baseline but predicts too many stops in 2025: 4.2 %
against 2.8 % of car-laps (ECE 0.014, baseline 0.006). On the first lap of a safety car it
was the opposite, with 34 % predicted and 54 % real. Circuit terms were tried and dropped:
they did not improve a season left out.

**Version 2 (2026-12-17)** is the same model on the same car-laps, with the tyres of nine races
dated correctly (decision X9). Before, a car about to stop already seemed to be on its new tyre
there, so the age of its old tyre was hidden. Log loss falls by 2 to 3 %. The Brier
score does not improve (0.0288 to 0.0290 in cross-validation, 0.0251 to 0.0252 on 2025).

**Version 3 (2026-12-22)** is the same model fitted on the stop rows of lap features version 7
(decision N15): cars that changed tyres during a lap-1 red flag (Monaco and Japan 2024) no longer
count as still needing a compound, and cars with a contradictory tyre history (Belgium 2025 among
them) are left out. Cross-validation on the same 37,240 car-laps falls from 0.1197 to 0.1174. Its
2025 score is on 22,170 car-laps, so it does not compare directly with version 2's. It still
predicts too many stops in 2025: 3.6 % of car-laps against 2.8 %.

**Version 4 (2026-12-26)** is version 3 with a correction on the first lap of a safety car (decision X14,
[`stop-forecast.md`](stop-forecast.md), section 6). There it predicts 37 % stops in 2025 instead of 33 %; real
were 54 %. No other lap changes. Version 4 is loaded by default.

Milestone 15 tested shifting these chances by the stops of the race so far. It improves the
forecast of rival stops (see [`competitors.md`](competitors.md)), but changed neither
race forecasts nor decisions on 2023–2024, so the optimiser does not use it.

## Results on 2025

Models fitted on 2023–2024; design frozen first; run once. The tables are from the repeat on
2026-12-17 with the corrected tyres of nine races (decision X9) and an unchanged design. Run
with the same code on the old data, the test gives the earlier results again (differences of
at most 0.02). **The correction changes the results very little:** +1.57 points against the
usual plan before and after, +1.34 against the teams before and after. The next action differs
in 83 of 406 decisions, without a gain or a loss.

**Mid-race forecasts** (22 dry races): mean position error in places.

| Distance | Running order | Usual plans | **Stop policy** | Real later stops (oracle) |
|---|---|---|---|---|
| 20 % | 2.80 | 2.64 | **2.57** | 2.44 |
| 40 % | 2.65 | 2.10 | **2.04** | 1.97 |
| 60 % | 2.35 | 1.95 | **1.91** | 1.76 |
| 80 % | **1.49** | 1.73 | 1.52 | 1.46 |

**Decisions** (406 in 20 races: cars in places 1, 3, 6, 9, 12 and 15 at 20/40/60 % distance
and when a neutralisation started). Each plan is played out in a *replay world*: rivals'
real stops, real neutralisations and retirements, and pace, tyre and pit-loss values fitted
on 2025 with hindsight. Points per decision, 90 % interval resampling whole races:

| | All 20 races | Without three races (see below) |
|---|---|---|
| Optimiser − usual plan | **+1.57** (0.97 to 2.17) | +1.57 (0.88 to 2.28) |
| Optimiser − teams' real stops | +1.34 (0.09 to 2.88) | **−0.10** (−0.39 to 0.18) |
| Usual plan − teams' real stops | −0.23 (−1.60 to 1.41) | −1.67 (−2.32 to −0.99) |

| Declared target | Result |
|---|---|
| Stop policy beats the average rate on log loss | **Met** |
| Forecast beats the running order at 20/40/60 % | **Met** |
| At 80 %, at most 0.05 places worse | **Met** (0.026; 0.046 before) |
| More points than the usual plan, 90 % interval above zero | **Met** |
| ≥ 80 % of sensitivity checks within 0.25 points of the best | **Met** (97.9 %) |
| One decision under 5 s | **Met** (3.4 s for a long race, with sensitivity; 4.5 s in Milestone 14) |

**Why the gain over the teams is not real.** In Montreal (2025-10), Barcelona (2025-09) and
Imola (2025-07) most of the field stopped, or was recorded as stopping, under a late
safety car. The replay keeps those stops fixed, so a car that stays out jumps to the front
and is hard to pass. These races were singled out **after** seeing the results, so the
right-hand column is a diagnosis, not a pre-declared test. Both columns are shown because
the first one alone misleads. In these three races the replay also misses the real results by
far more: 1.67 places on average with them, 1.05 without.

## Choices made on 2023–2024

Each season was scored with models fitted on the other.

* **Soft stints.** At first the optimiser chose softs in 42 % of 2024 decisions and lost
  0.5 points on those against the teams. So limits of 30, 20 and 12 laps were compared
  (points per decision; run again on feature set `lap` v3, see below):

  | Soft limit | Against the teams: 2023 | 2024 | Both | Against the usual plan: both |
  |---|---|---|---|---|
  | 30 laps | +0.22 | −0.06 | +0.07 | +0.58 |
  | **20 laps** | +0.18 | +0.22 | +0.20 | +0.72 |
  | 12 laps | +0.14 | +0.39 | +0.28 | +0.79 |

  12 scored best, but only because of 2024 (2023 prefers 30), and would rule out stints
  teams often run (median soft stint before a stop: 13 laps), so 20 was chosen. The
  differences are small next to the width of the intervals.
* Over both seasons the final setting gained +0.72 points (0.36 to 1.10) on the usual plan
  and +0.20 (0.02 to 0.39) on the teams' stops. On 2023 alone neither gain is clear: +0.35
  (−0.03 to 0.85) and +0.18 (−0.02 to 0.38).
* **Correction (2026-12-15).** The gain over the usual plan was first given as +0.97, and
  +0.88 for 2023. Cars in four early races of 2023 counted as not having stopped, so the
  usual plan they were compared with often had a stop too many and was easy to beat. The
  comparison with the teams' stops and the order of the limits did not change.
* At 80 % distance the forecast missed the 0.05 limit on 2024 (1.15 against 1.05) and beat
  the running order on 2023 (1.17 against 1.32).

## No extra stop without a clear gain (Milestone 36)

In Milestone 35 a small change made the planner add stops it expected to be worth only about 0.05 points; the
replay said they cost about 2. So a plan with more stops must now beat the best plan with fewer by more
than two standard errors of the simulated difference (`OptimiserConfig.extra_stop_z = 2`).

Points per decision with the rule minus without it, in the replay world, 90 % interval resampling whole
races. Target, frozen before scoring: mean above zero and interval above −0.05; 2025 decides. All
seasons were already seen.

| Season | Decisions (races) | Changed | Difference | |
|---|---|---|---|---|
| 2025 | 406 (20) | 9 | +0.003 [−0.016, +0.019] | **Met** |
| 2026 | 465 (21) | 14 | +0.011 [−0.010, +0.032] | **Met** |
| 2024 | 407 (21) | 17 | +0.036 [+0.011, +0.066] | **Met** |

Adopted (`OPTIMISER_VERSION` 3). With the rule off, 27 decisions in three races are identical to the commit
before; with it on a decision takes 1.02 times as long.

* **The gain is small and only clear in 2024.** The rule changes 2–4 % of decisions. It prevents a few
  costly extra stops and causes a few losses (Imola 2025, Verstappen: −3.3 points).
* It is **off for team decisions**, which were not scored with it.
* It was scored on fresh decisions. In a running race a plan advised before is also kept unless clearly
  beaten; the two rules together were scored in Milestone 37, below.
* It filters simulation noise only. It cannot stop an extra stop the planner is wrongly sure of
  (Milestone 37, [`simulation.md`](simulation.md)).
* Results of earlier milestones were measured without it.
* A record says so when the rule passed over a plan with a higher score.

Scripts and raw results: `data/reports/m36/` (local).

### Through whole races (Milestone 37)

One car per race was followed lap by lap, with the rule and without it, both keeping an advised plan unless
clearly beaten. Points per lap of the advice in force, with minus without, in today's replay world; 90 %
interval resampling whole races. Limits, frozen before scoring: at most 0.05 points worse and at most 1.10
times as many changes of mind. All seasons were already seen.

| Season | Laps (races) | Advice differs | Difference | Changes of mind, with / without | |
|---|---|---|---|---|---|
| 2024 | 1,093 (21) | 6 | +0.020 [+0.000, +0.043] | 16 / 21 | **Met** |
| 2025 | 1,028 (20) | 8 | +0.037 [+0.008, +0.072] | 26 / 29 | **Met** |
| 2026 | 982 (21) | 9 | +0.011 [+0.002, +0.023] | 41 / 45 | **Met** |
| Pooled | 3,103 (62) | 23 | +0.023 [+0.010, +0.037] | 83 / 95 | **Met** |

The rule stays on. The advice differs on only 23 laps, and most of the gain comes from a few of them: on lap 1
the planner without the rule told the leader to stop on lap 2.

Scripts and raw results: `data/reports/m37/` (local).

### Cheap stops for every plan (Milestone 38)

The planner rates an extra stop too high. One cause: a planned stop can be brought forward under a safety car,
but a plan without another stop can never take a cheap one. The trial let every plan take one extra stop under a new safety car
or VSC where that was worth more. Points per decision, with minus without, 90 % interval resampling whole races. Targets,
frozen before scoring: pooled mean above zero, pooled interval above −0.05, each season at least −0.05, in both replay
worlds. All seasons were already seen.

| | Decisions (races) | Changed | Today's replay world | Corrected tyre age |
|---|---|---|---|---|
| 2024 | 407 (21) | 114 | +0.087 [−0.007, +0.205] | +0.051 [−0.025, +0.144] |
| 2025 | 406 (20) | 92 | −0.058 [−0.313, +0.173] | −0.079 [−0.341, +0.157] |
| 2026 | 465 (21) | 63 | +0.019 [−0.007, +0.046] | +0.015 [−0.009, +0.040] |
| Pooled | 1,278 (62) | 269 | +0.017 [−0.078, +0.099] | −0.003 [−0.099, +0.078] |

**Missed**, because of 2025 and the wide intervals. It stays off (`OptimiserConfig.cheap_stops`, decision X11) and was not scored
through whole races. It did what it was meant to: where the number of stops changed, there were always fewer. A decision took 1.37 times as long.

**For information, measured after the verdict.** The replay above never lets a car make the cheap stop its plan counted on. When both
plans may make it, by the planner's own rule, the changes are +0.101 [−0.002, +0.220] in 2024, +0.016 [−0.135, +0.165] in 2025 and
−0.004 [−0.055, +0.045] in 2026. So the 2025 loss may come partly from the measure. This was not a target, and it changes nothing: a new
trial needs a replay in which cars follow such a rule, with targets set beforehand.

Scripts and raw results: `data/reports/m38/` (local).

### Cheap stops again, in a replay that can react (Milestone 39)

**The replay.** Advice is judged by driving the rest of a real race with the advised plan. Until now that plan was fixed, so the car never
made an unplanned stop when a safety car came out. In 2024, 45 % of 249 real cars stopped within three laps of a new safety car or VSC.
With `DecisionConfig.replan` (`apex.strategy.replanning`, decision X12) today's planner decides again on the lap a safety car or VSC comes out, from
the replayed race at the end of the lap before and the knowledge that the track is neutral, for every plan compared. Rivals keep their real stops.
It is a setting of the evaluation, off by default; advice, simulator and ghosts do not change. With it off, the 38 decisions
of two races recomputed as a check are identical.

Targets were frozen before scoring. All seasons were already seen, and a simpler version of this replay had
already given +0.036 for cheap stops, so a pass is weaker evidence than it looks.

**Does the replay behave like real teams?** Stop or no stop within three laps of a new safety car or VSC, real cars:

| | Cars (races) | Planner agrees with the team | "Never stops" agrees |
|---|---|---|---|
| 2024 | 156 | 76.3 % | 61.5 % |
| 2025 | 229 | 68.6 % | 61.6 % |
| 2026 | 543 | 66.7 % | 64.5 % |
| Pooled | 928 (35) | 68.8 % | 63.3 % |

Met, but modestly: the pooled difference is +0.055 with a 90 % interval of −0.047 to +0.163. The planner stops more often than teams
(52.5 % against 36.7 %; safety car 79.7 % against 47.6 %). Under a VSC it agrees no better than "never stops" (70.1 % against 70.4 %).

**Cheap stops.** Points, with minus without, 90 % interval resampling whole races:

| Target | 2024 | 2025 | 2026 | Pooled | |
|---|---|---|---|---|---|
| One decision, today's replay world | +0.070 [−0.034, +0.195] | +0.184 [+0.054, +0.315] | +0.010 [−0.012, +0.034] | +0.084 [+0.028, +0.148] | **Met** |
| The same, corrected tyre age | +0.026 [−0.070, +0.131] | +0.169 [+0.046, +0.295] | +0.014 [−0.010, +0.044] | +0.067 [+0.014, +0.127] | **Met** |
| Pooled mean above zero without any one race | | | | lowest +0.064 and +0.047 | **Met** |
| Whole races: at most 0.05 points per lap worse | +0.054 [−0.041, +0.183] | +0.335 [+0.086, +0.628] | +0.060 [+0.001, +0.138] | +0.149 [+0.052, +0.263] | **Met** |
| Whole races: changes of mind at most 1.10 × today's, each season | 15 / 16 | 29 / 26 | 36 / 41 | 80 / 83 | **Missed** |

**Not adopted.** In 2025 the advice changed its mind 1.115 times as often as today: 29 against 26, where 28 would have passed. The three
extra changes come from two races (2025-09: 4 against 2, 2025-20: 2 against 1); over all seasons there were fewer changes than today.
That is within what chance does to such small counts, but the limit was set beforehand and is not loosened afterwards. `CHEAP_STOPS` stays
empty. A decision took 1.37 times as long when measured in Milestone 38 (limit 1.5); it was not measured again.

The gain is uneven. Zandvoort 2025, with several safety cars, carries much of the single-decision result. In the whole races of 2024 one race
(2024-15) carries all of it: without it the mean is −0.012. Without the most helpful race (2025-02) the pooled figure is +0.099.
Milestone 38's loss in 2025 (−0.058) came from the old replay, which never let a car take the stop its plan counted on.

**The rule against unclear extra stops** (Milestone 36, on) in the new replay: +0.017 [+0.005, +0.030] points per decision, and +0.016 [+0.006, +0.026]
with corrected tyre age; above zero in every season. It stays on.

**Limits.** Agreeing with teams does not mean being right. A safety car that came out after a car had passed the pit entry could not have been
used on that lap; the replay ignores this for all plans alike.

Scripts and raw results: `data/reports/m39/` (local).

### Cheap stops once more: too slow for live advice (Milestone 43)

Since Milestone 39 simulated rivals react at once to a safety car and stop more realistically, so the option was to be scored again on today's planner. Targets were frozen
first, to be judged in order and stopped at the first miss: speed, single decisions, whole races.

Live waits for one car, three whole races of 2025 (03, 10, 16), one at a time on an otherwise quiet computer. The race waits for every calculation as long as it really takes:

| | Advice | Typical | 95 % within | Slowest | Over 5 s | |
|---|---|---|---|---|---|---|
| Limit | | | 5 s | | | |
| Today | 178 | 3.2 s | 5.6 s | 7.7 s | 19 | not a target here, but over the limit |
| With cheap stops | 177 | 3.7 s | 6.4 s | 8.3 s | 45 | **Missed** |

One decision alone took 1.28 times as long (limit 1.5, **met**).

**Not adopted.** `CHEAP_STOPS` stays empty. Single decisions and whole races were not scored, so nothing new is known about the quality of the advice. The option can only pass
once live advice is clearly faster; it would then need the same frozen targets, not looser ones.

**Today's advice misses the limit too.** Milestone 19 measured 4.9 s for the same races and cars. Why it is slower now was not examined; the simulator, the caution rule and the state
of the computer have all changed since.

**The method was changed once,** before the runs above. The first try ran 15 minutes of each race at true speed, all three side by side, and 15 of 36 waits were over 5 s. That was
harder than needed, and the first wait of each race was the replay catching up on skipped time. The project's own measurement (`apex live evaluate-timing --kind measure`) has neither fault.

Scripts and raw results: `data/reports/m43/` (local).

## Data problems found on the way

* **OpenF1 has no pit records for the first six races of 2023.** The feature store
  held "no stop" there, which is wrong. The stop policy leaves those races out, and
  strategies are inferred from the stints and flagged. Feature set `lap` v3 has since fixed
  the store (decision X8), and the 2023–2024 decisions above were run again on it. The
  2023–2024 mid-race forecasts and the 2025 results were not: those forecasts still count
  cars in the affected 2023 races as not having stopped, and 2025 uses them for training
  only.
* **Driving through the pit lane behind a safety car is recorded as a stop**, with a one-lap
  stint each time (about 7 % of stops). Stops on consecutive laps now count once. A single
  field-wide drive-through, as Montreal may have been, is still counted.
* **A car in the pit lane crosses the line before its stop**, so the race state showed old
  tyres and hid most of the lost time.

The last two also affect Milestones 12 and 13, whose evaluations were run again; see
`simulation.md` and `pit_windows.md`.

## Limitations

* Simulated outcomes cannot prove that a plan would have beaten a team's. In the replay,
  rivals do not react to the focus car, and each plan is scored once rather than
  re-decided as the race goes on.
* 2025 is not a clean test: earlier milestones had already been checked on it.
* Dry, uninterrupted racing only. Decisions are declined when cars are on wet-weather
  tyres or the race is stopped; a future red flag (a free tyre change) is not considered.
* The tyre curve has no cliff and flatters long soft stints; the stint limits are a
  guard, not a model. Which tyre sets a team has left is unknown.
* The car's own pace is held constant, and a neutralisation in progress is assumed to last
  one more lap.
* Races with special tyre rules (Monaco 2025, Qatar 2023 and 2025) were left out of the
  decision test, and the optimiser does not know those rules.
* One car at a time. Teammate coordination, rival profiles and full recommendation records
  belong to Milestones 15–17.

## Reproducing

```powershell
.\.venv\Scripts\apex models stop-policy train
.\.venv\Scripts\apex strategy optimise --event 2025-05 --driver norris --laps 18-19
.\.venv\Scripts\apex strategy evaluate --workers 12
```

`stop_policy` v1, v2 and v4 were registered from uncommitted code (`-dirty` code version) and are fitted
on 2023–2025, so decisions for those races are not forward tests.
