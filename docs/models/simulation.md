# Model card: race simulator and start model (Milestone 12)

The race simulator (`apex.simulation`) plays a whole race forward many times. Every
number below comes from `apex simulate evaluate`, which reproduces the 2025 season
with every component fitted on 2023–2024 only. Decisions S1–S7 in the architecture
record the design. The start model is registered as `start` v1
(`apex models start train`).

**In short:** with the strategies the cars really used, the simulator ranks
finishers better than the grid order or the race-pace prior. Before the race, with
every car on the circuit's usual plan, it still beats the grid. With known strategies
its interval coverage meets the declared ±5-point target; before the race its 50 %
intervals are too narrow (44 % of results), so the target is missed there. Several fixes were made after seeing 2025 results (see
*How honest is the 2025 test*), so the 2025 numbers are somewhat optimistic.

> **Corrected in Milestone 13 (engine version 2).** Version 1 wrongly held cars up
> behind a car in the pit lane. The random time lost that way widened the
> intervals, so the original coverage (51.3 % and 56.3 % at 50 %) looked better than
> it was. All reproduction numbers below are from the corrected engine, with the
> car-pace spread recalibrated afterwards (factor 0.5 instead of 0.25).
>
> **Run again in Milestone 14** after two fixes to the real strategies: drives through the
> pit lane behind a safety car no longer count as extra stops, and the first six races of
> 2023 take their stops from the stints. Every target keeps its result.

> **Made before the correction of early tyre stints** (2026-12-17, decision X9). In nine races
> the new tyre was dated one lap early. The results below are as measured then. **Milestone 29
> measured them again on 2026-12-22** ([`results-refresh.md`](results-refresh.md)): no target turned from met
> to missed. The tests that
> were, in [`pit_windows.md`](pit_windows.md) and
> [`strategy_optimiser.md`](strategy_optimiser.md), changed little.

## What it simulates

Each Monte Carlo iteration runs a full race, vectorised over iterations. The engine
uses only the model interfaces in `apex.models.protocols`, so a different model can
be dropped in.

| Part | Source | How it enters |
|---|---|---|
| Lap 1 | `start` model | Positions after lap 1 from the grid, plus a lap-1 retirement chance; gaps by position from history |
| Car pace | `practice` priors (qualifying gap + season form) | Drawn once per iteration from the 80 % interval, scaled by a factor chosen on 2024 (S6) |
| Tyres | `practice` wear priors and compound offsets | Wear drawn once per iteration per compound; lap time grows with tyre age |
| Fuel and track | Practice race fit | A trend per lap |
| Lap noise | History | Normal, SD 0.24 s (robust, from lap-to-lap changes) |
| Pit stops | `pit_loss` model | Loss drawn per stop from its 80 % interval; a fitted fraction under SC/VSC |
| SC / VSC | `safety_car` hazard | Deployment chance per lap, lap 1 included, higher just after a restart; lengths drawn from history |
| Passing | `overtake` curve | In the order at the start of the lap, a car within 1.5 s of the car ahead passes with the curve's probability or is held 0.4 s behind |
| Retirements | History | Constant rate per lap (0.18 % per car-lap) |
| Strategies | Actual, or the circuit's most common plan | Stops on planned in-laps; when assumed, each stop moves by a normal draw (SD 7.4 % of race distance) |

Under a safety car the field closes up (0.8 s a place) and nobody passes. Under a VSC
everyone loses the same time, so gaps hold. Neutralised laps take 1.60 × (SC) and
1.22 × (VSC) the race's base lap, both measured from 2023–2024 races.

**Modes.** Monte Carlo (default 2,000 iterations), or deterministic: one run with
every random element at its central value. All randomness comes from named streams
of one seed, so a seed reproduces a run exactly. Two setups run with the same seed
share their random numbers, so a strategy change is compared on the same races
(common random numbers).

## Start model (`start` v1)

> **2026 season (Milestone 21):** `start` v2 (2026-12-18) is fitted on 2023–2026, each 2026 race counted 10 times: RPS 0.0615 against 0.0618 on races 12–23 of 2026, 80 % ranges 85.6 %. The numbers below are those of v1. See [`season-check.md`](season-check.md).

Lap-1 position from the grid. Candidates: no change from the grid (baseline); the
grid plus changes resampled from the same block of four grid slots (`bucket`); and a
latent score `grid + noise` with the noise growing down the grid and a small pull
toward season-form rank (`latent`). Selection is by ranked probability score (RPS)
in race-grouped 5-fold CV on 2023–2024 (45 races). The 2025 forward test covers
23 races.

| Kind | CV RPS | CV MAE | 2025 RPS | 2025 MAE | 2025 cov80 |
|---|---|---|---|---|---|
| grid (baseline) | 0.0807 | 1.472 | 0.0599 | 1.088 | 0.40 |
| bucket | 0.0614 | 1.473 | 0.0475 | **1.073** | 0.91 |
| latent (chosen) | **0.0606** | **1.462** | 0.0477 | 1.144 | 0.91 |

`latent` was chosen by CV. On 2025 its probability score is as good as `bucket`'s,
but its median position is worse than the grid (MAE 1.144 against 1.088). The grid
is a strong point forecast for lap 1. The model's value is the spread, not the
median. Inclusive 80 % intervals over-cover discrete positions by construction.
v1 was refitted on 2023–2025 for registration (spread 1.0, slope 2.0, form weight
0.1, lap-1 retirement 2.8 %).

## Reproduction of 2025

Components refitted on 2023–2024 (pit loss on 2018–2024); 21 dry races of 2025
simulated, none skipped; 2,000 iterations each; seed 7. Positions of retired cars
count after the classified cars, by laps completed.

* **Baselines:** finishing order equal to the grid, and order by the race-pace
  prior. Each becomes a distribution through the spread of finish-minus-grid seen
  per grid slot in 2023–2024, so it can be scored with the same metrics.
* **Coverage:** central intervals of the randomised probability integral transform
  (PIT). These are uniform when the forecast is calibrated, unlike inclusive
  quantile intervals of integer positions.

| Setting | RPS | MAE (places) | Rank corr. | Cov. 50 % | Cov. 80 % | Brier win | Brier podium | Brier top 10 |
|---|---|---|---|---|---|---|---|---|
| Known strategies | **0.1098** | **2.83** | **0.697** | 0.458 | 0.771 | **0.0312** | **0.0622** | **0.1527** |
| Assumed strategies (pre-race) | 0.1172 | 3.08 | 0.661 | 0.444 | 0.776 | 0.0343 | 0.0639 | 0.1636 |
| Grid order | 0.1244 | 3.22 | 0.665 | 0.506 | 0.759 | 0.0340 | 0.0663 | 0.1633 |
| Pace-prior order | 0.1298 | 3.39 | 0.634 | 0.482 | 0.745 | 0.0378 | 0.0732 | 0.1737 |

| Declared target | Result |
|---|---|
| Beat both baselines on MAE and RPS with known strategies | **Met** (RPS 0.1098 vs 0.1244 / 0.1298; MAE 2.83 vs 3.22 / 3.39) |
| Beat the grid in the pre-race setting | **Met** (RPS 0.1172 vs 0.1244; MAE 3.08 vs 3.22) |
| Interval coverage within ±5 points | **Met with known strategies** (45.8 %, 77.1 %); **missed before the race** at 50 % (44.4 %; 80 % is 77.6 %) |
| 2,000 iterations × 20 cars × ~60 laps under 5 s | **Met**: 0.38 s for 56 laps on the development machine |

**Safety cars.** Simulated chance of at least one SC or VSC: 0.60 a race against
0.71 observed in 2025 (0.63 in 2023–2024). SCs per race: 0.58 against 0.57.
VSCs per race: 0.38 against 0.52. The Brier score of "any neutralisation" is 0.202,
against 0.211 for the 2023–2024 rate, which 2025 exceeded.

**Winner's race time.** The median error is −50 s (simulated races too fast) and
the median absolute error 114 s. Stored race times include red-flag suspensions,
which are not simulated. No target was declared for this.

## How honest is the 2025 test

The car-pace spread factor was chosen across 2023 and 2024 by RPS with known
strategies; each season was reproduced with components fitted on the other.

| Factor | RPS 2023 | RPS 2024 | Mean RPS | Cov. 50 % | Cov. 80 % |
|---|---|---|---|---|---|
| 0.25 | 0.1124 | 0.0923 | 0.1023 | 0.437 | 0.773 |
| **0.5** | 0.1113 | 0.0925 | **0.1019** | 0.486 | 0.791 |
| 0.75 | 0.1111 | 0.0932 | 0.1021 | 0.525 | 0.820 |
| 1.0 | 0.1121 | 0.0948 | 0.1035 | 0.555 | 0.833 |

0.5 and 0.75 are nearly tied (0.10190 and 0.10215). 2024 alone preferred 0.25, the
earlier choice; 2023 preferred 0.75. 2025 was not used for the choice.

These changes were made **after** seeing 2025 reproduction results. Each fixes a
defect or a mis-specified metric, and all are kept, but the 2025 numbers are
therefore not a clean forward test:

1. Deployments on lap 1 were not evaluated at first; adding them raised simulated
   SCs per race from 0.46 to 0.58.
2. Neutralised-lap factors were measured from history instead of fixed values
   (1.35 / 1.30).
3. Coverage switched from inclusive quantile intervals, which over-cover integer
   positions, to the randomised PIT.
4. Stop-lap uncertainty for assumed strategies (calibrated on 2023–2024) was added
   after the pre-race setting covered only 34 % at 50 %. With it, RPS went from
   0.1198 to 0.1136 (engine version 1).
5. The pit-lane blocking bug was found in Milestone 13 on 2024 undercuts and fixed
   (engine version 2). Pre-race RPS went from 0.1136 to 0.1184.
6. The spread factor was then reselected on 2023 and 2024 instead of 2024 alone,
   because the corrected 2025 intervals were seen to be too narrow. The choice
   itself uses no 2025 data. The 50 % coverage rose from 43.0 % to 47.0 % (known)
   and from 37.2 % to 42.7 % (pre-race), and pre-race RPS fell from 0.1184 to 0.1172.
   2025 was run once with the new factor.
7. The strategy fixes of Milestone 14 (above) were found on 2023–2024 data. 2025 was run
   once more: 50 % coverage went from 47.0 % to 45.8 % (known) and from 42.7 % to 44.4 %
   (pre-race).

## Closing up behind a safety car (Milestone 33)

**Built, not adopted.** Before this milestone the simulator put every car 0.8 s per place behind the
leader on the first safety-car lap. Real fields take about four laps. The gradual version is much
closer to reality, but it missed two of the seven targets that had to hold together, so it stays off
(`SC_CLOSING = ()`, decision S8). Every season had been seen before: all numbers here are
**already seen**.

### The rule

The gap to the leader beyond the settled one (0.8 s per place) shrinks by a share each lap, measured on
the real gaps of 19 safety cars in 2023–2024 (1,140 car-laps, cars that did not stop):

| Safety-car lap | 1 (it comes out) | 2 | 3 | 4 | 5 and later |
|---|---|---|---|---|---|
| Share of the excess gap left | 1.40 | 0.45 | 0.27 | 0.36 | 0 |

On the first lap gaps grow, because the leader slows down last. A share fitted better than a fixed
number of seconds per lap (held-out races: 5.9 s against 6.7 s mean error). Nothing was tuned on
undercuts, finishes or advice. A safety car drawn by the simulator starts on the lap after it came out,
so its first simulated lap applies the first two shares together. The race state counts the safety-car
laps already run. `RaceSetup.sc_closing` switches it on for one setup.

### Targets, frozen before scoring

Old is the simulator as it was; new has the gradual rule. The new rule becomes the default only if all hold.

| Target | Result | |
|---|---|---|
| S1 Gap error after safety-car laps 1 to 4, 2025–2026: lower on each | 29.5 → 8.3 s, 16.7 → 6.2 s, 5.9 → 3.8 s, 3.7 → 3.3 s | **Met** |
| S2 Real undercuts with a safety car, 2024–2026 (110): Brier score below the old one and below the cases' own rate | 0.373 → 0.257, own rate 0.124 | **Missed** (better than before, worse than the rate) |
| S3 Other real undercuts: at most 0.005 worse in any season | no change in any season (738 cases) | **Met** |
| S4 Hindsight ghosts, finishing error: at most 0.02 places worse in any season | 2024 1.185 → 1.183, 2025 1.953 → 1.514, 2026 1.530 → 1.375 | **Met** |
| S4 … and lower in the 25 races with a stop under a safety car | 2.196 → 1.647 places | **Met** |
| S5 Race and mid-race forecasts, 2025: RPS at most 1 % worse | pre-race 0.1173 → 0.1174; mid-race within 0.4 % at every distance | **Met** |
| S6 Advice, all 871 decisions of 41 races in 2025–2026: at most 0.05 points per decision worse, judged in the old and in the new replay world | −0.003 (old world), +0.033 (new world) | **Met** |
| S6 … and the 94 decisions as a safety car starts no worse in either world | −0.114 (old world), +0.144 (new world) | **Missed** (in the old world) |
| S7 With the setting off, every number identical to the last commit | 112 simulated runs in 7 races, all identical | **Met** |

### Why S2 is missed

The error left is mostly in one pattern: a car stops on the lap the safety car comes out, and the rival
just ahead stops one lap later (16 cases). The simulator puts the car 4.2 s ahead afterwards; really it was
3.6 s behind. The new rule hardly changes these (chance given 100 % → 92 %, happened 25 %).

- It is not a matter of timing: all 21 cars with a known stop time that stopped on the lap the safety car
  came out had pitted 38 to 213 s **after** it was deployed.
- A stop on the first safety-car lap cost a median 16.0 s against a car nearby that stayed out (95 stops).
  Only 9 such stops exist for the second lap (18.9 s) and 4 for the third, too few to say whether a later
  stop is cheaper.
- So the cause is **not known**. The closing shares were measured on cars that did not stop; how a car
  rejoins the queue after its stop was not measured.

### Why S6 is missed

The two worlds disagree: each prefers the planner that shares its own rule. The 90 % intervals are wide
(−0.44 to +0.19 and −0.15 to +0.45 points), so 94 decisions show neither a gain nor a loss. 2025 is
worse in both worlds (−0.60 and −0.05), 2026 better in both (+0.16 and +0.25). In 2026 the advice as a
safety car starts still loses to the circuit's usual plan under both rules, so this fault does not
explain that loss.

### Lapped cars

In 23 safety cars of 2025–2026, 44 cars were lapped when it came out; 26 of them were on the lead lap at its
end. The simulator lets all of them catch up. This was not changed.

### A mistake found on the way

Two scoring scripts mixed up sprint and race safety cars of the same weekend and first counted 98 and 92
cases instead of 110. They were corrected and run again with the same frozen targets. The verdicts did not
change.

Scripts and raw results: `data/reports/m33/` (local).

## Age of a newly fitted set (Milestone 35)

In the lap data and the tyre model's training a set's age is the laps already done on it: 0 on the out-lap,
1 on the lap after. The simulator counts 1 and 2, so every set fitted in a simulated race is one lap too old:
about 0.06 s a lap, 1.1–1.9 s over 25 laps. Sets already on the car, and the race start, are right.
`RaceSetup.new_set_age` (default `NEW_SET_AGE = 1.0`) sets the age on the out-lap in the engine, the
optimiser's quick ranking, pit windows, cars in the pits and followed ghosts. 0.0 is the correct count.

Not changed: the simulator still takes every fitted set as new, although about a quarter of real ones are
used.

### Targets, frozen before scoring

2024 decides; all seasons were already seen. Any miss keeps the correction off.

| Target | 2024 | 2025 | 2026 | |
|---|---|---|---|---|
| A1 Tyre age equals the lap data on every lap after a stop | 7,550 of 7,550 laps (before: 0) | 7,020 of 7,020 | 3,770 of 3,770 | **Met** |
| A2 Mean error of the gap to rivals 10 laps after a stop, closer to zero (figures corrected, see below) | +1.11 → +0.50 s | +0.84 → +0.17 s | −0.97 → −1.60 s | **Met** in 2024 and 2025, **missed** in 2026 |
| A2 … 20 laps after | +1.21 → +0.13 s | +0.48 → −0.71 s | −0.21 → −1.17 s | **Met** in 2024, **missed** in 2025 and 2026 |
| A3 Hindsight ghosts, finishing error at most 0.05 places worse | 1.185 → 1.192 | 1.953 → 1.958 | 1.530 → 1.538 | **Met** |
| A4 Undercut chances, each with its own refitted correction, Brier at most 0.005 worse | 0.2101 → 0.2094 | 0.2008 → 0.2008 | 0.1846 → 0.1844 | **Met** |
| A5 Replayed advice, 90 % interval above −0.05 points per decision (old / corrected replay world) | −0.107 [−0.203, −0.025] / −0.088 [−0.170, −0.018] | −0.087 [−0.172, −0.016] / −0.076 [−0.156, −0.009] | −0.022 [−0.079, +0.036] / −0.018 [−0.074, +0.038] | **Missed** |
| A6 Same numbers with the switch off; decision time at most 1.1 × | 48 of 48 simulated cases in 3 races identical; 1.00 × | | | **Met** |

So the correction is built and **off**. Engine version and registered models are unchanged, and nothing was
refitted for use.

### Why A5 is missed

Of 1,278 decisions 216 changed. In 58 the corrected planner makes one stop more, and these carry the
loss: −34, −36 and −12 points in the three seasons (corrected world). Changes that keep the number of
stops add up to about nothing (−2, +5, 0). The old fault makes stopping look 1–2 s dearer than the model
says, which held the planner back from extra stops that do not pay in the replay.

- The planner and the replay world use the same pit loss, and their tyre wear differs in no consistent
  direction (2024: the world wears softs faster; 2025: slower). So neither explains the loss.
- This section first said the replay world might charge stops too much, because A2 showed them 1.7–2.7 s too
  slow. That was a fault in the A2 measure, found in Milestone 36.

**Correction (Milestone 36).** The A2 figures were first given as +3.12 → +2.59, +2.27 → +1.67, +1.05 → +0.49 s
(10 laps) and +3.61 → +2.70, +3.12 → +2.07, +5.48 → +4.74 s (20 laps), all "met". The measure counted rivals
that had stopped on the lap before: their slow out-lap was in the real change but not in the simulated one.
The table has the corrected figures. 2024 decided, so the verdict on the milestone does not change.

For information only, the followed ghosts of Milestone 34 on generated races, repeated with the correction:
the 80 % ranges hold 84.5 % (before 85.4 %; the target then was 75–85 %), and the error 20 laps later is 1.43
places (before 1.40). Following stays off: it still slows the advice.

Scripts and raw results: `data/reports/m35/` (local).

## What a simulated stop costs (Milestone 36)

Milestone 35 reported simulated stops as 1.7–2.7 s too slow against rivals. **They are not: the measure was
wrong** (see the correction above). Without rivals that had just stopped themselves, and with the tyre age
corrected, the mean error is:

| Laps after the stop | 2024 | 2025 | 2026 |
|---|---|---|---|
| 1 | −1.09 s [−1.94, −0.36] | −0.18 s [−0.80, +0.40] | −3.67 s [−6.90, −1.07] |
| 3 | −0.75 s [−1.84, +0.14] | +0.20 s [−0.47, +0.82] | −2.97 s [−6.28, −0.35] |
| 10 | +0.50 s [−0.80, +1.65] | +0.17 s [−0.97, +1.24] | −1.60 s [−4.02, +0.48] |
| 20 | +0.13 s [−1.95, +2.25] | −0.71 s [−3.10, +1.47] | −1.17 s [−5.03, +1.54] |

Plus = the simulated car is too slow. 90 % intervals resample whole races. The larger 2026 means come from
few cases: the medians there lie between −0.5 and +0.4 s.

Before the fault was found, causes were tested one at a time on 2024 with the faulty measure (error 2.59 s
after 10 laps). None reached the 25 % the frozen rule asked for: whole-race car pace removed 10 %, dirty air
6 %, no interaction between cars 2 %; season-fitted tyres 9 % and season-fitted overtaking 0 % (14 races). On
real clean laps the pace forecast 4–11 laps after a stop is unbiased against the cars that stay out
(2024: −0.02 s a lap [−0.12, +0.09]). So **no correction was built** (Part B), and its targets B1–B4 were not
scored.

What the search did find, not changed:

- **Dirty air is not simulated.** The tyre model measures 0.42, 0.18 and 0.08 s a lap within 1, 1–2 and 2–3 s
  of the car ahead.
- **A pass costs nobody time** and can move a car forward faster than its own pace.
- **Overtaking on fresh tyres is too rare:** with a set at least 8 laps fresher and at most 10 laps old, cars
  passed on 36 % of laps, the model says 28 % (681 cases, 2024). Among equal tyres within 1 s it is too
  frequent (7 % against 11 %).
- **Places 1–5 gain too little after a stop** (+2.6 s after 10 laps), places 11–15 too much (−2.9 s). They
  cancel in the mean. Cause not known.

Scripts and raw results: `data/reports/m36/` (local).

## The tyre-age correction with the caution rule (Milestone 37)

The correction of Milestone 35 lost points through extra stops, and Milestone 36 added a rule against extra stops
without a clear gain. Here the two were scored together: points per decision with the correction minus
without it, the rule on in both, 90 % interval resampling whole races. All seasons were already seen. Targets,
frozen before scoring: pooled interval above −0.05, and each season's mean at least −0.05, in both replay
worlds.

| | Decisions (races) | Changed | Old replay world | Corrected replay world |
|---|---|---|---|---|
| 2024 | 407 (21) | 46 | −0.089 [−0.162, −0.027] | −0.071 [−0.129, −0.020] |
| 2025 | 406 (20) | 77 | −0.026 [−0.060, +0.003] | −0.018 [−0.049, +0.008] |
| 2026 | 465 (21) | 73 | −0.018 [−0.076, +0.039] | −0.015 [−0.071, +0.040] |
| Pooled | 1,278 (62) | 196 | −0.043 [−0.076, −0.012] | −0.034 [−0.063, −0.006] |

**Missed**, both targets in both worlds. The correction stays off. Its targets for advice through a race, team
decisions, ghosts and undercuts could no longer change that and were not scored.

**Why the rule does not help.** In 48 decisions the corrected planner still makes an extra stop, and these carry
the loss (corrected world: −26, −12 and −10 points in the three seasons). It expects +0.21 from them on
average (points plus 0.05 per place), mostly far beyond two standard errors; the replay gives −1.23. The rule
filters simulation noise. This is not noise: the planner's own race makes extra stops look better than the
replayed one does. Why is not known. The correction should not be tested again before that is.

Scripts and raw results: `data/reports/m37/` (local).

## Tyre freshness in overtaking (Milestone 38)

**The fault.** In the simulator, cars on fresh tyres overtake too rarely. The overtaking model
([auxiliary.md](auxiliary.md)) knows tyres only through the tyre model's expected lap time. Pairs in which the car behind has
a set at most 10 laps old and at least 8 laps fresher, chance of a pass on the lap, fitted on the seasons before:

| | Pairs | Real | Today | With two age terms |
|---|---|---|---|---|
| 2024 | 681 | 35.5 % | 27.5 % | 33.8 % |
| 2025 | 784 | 31.8 % | 26.1 % | 28.4 % |
| 2026 | 542 | 36.3 % | 29.5 % | 33.4 % |

**The trial.** The overtaking model got two more terms, laps fresher and laps older than the car ahead, and the simulator passes
it the ages. Everything was already seen; the form had been found on the same seasons. Targets were frozen before scoring.

| Target | 2024 | 2025 | 2026 | Pooled | |
|---|---|---|---|---|---|
| Overtaking log loss lower in all, interval below 0 in two | 0.1476 → 0.1439 | 0.1264 → 0.1211 | 0.1975 → 0.1900 | | Met |
| Fresh-tyre passes closer to the real rate | yes | yes | yes | | Met |
| One decision: change in points, each season ≥ −0.05, pooled interval above −0.05, today's replay world | +0.016 | +0.027 | +0.022 | +0.022 [−0.003, +0.047] | Met |
| The same, replay world with corrected tyre age | +0.016 | +0.019 | +0.026 | +0.021 [−0.002, +0.045] | Met |
| Ghosts with hindsight: finishing error at most 0.05 places worse | 1.185 → 1.177 | 1.953 → 1.941 | 1.530 → 1.540 | | Met |
| Undercut Brier score at most 0.005 worse | 0.2101 → 0.2104 | 0.2008 → 0.2011 | 0.1846 → 0.1848 | | Met |
| Whole races: at most 0.05 points per lap worse | +0.041 [−0.052, +0.125] | +0.027 [−0.023, +0.084] | −0.022 [−0.065, +0.016] | +0.017 [−0.023, +0.054] | Met |
| Whole races: changes of mind at most 1.10 × today's | 18 / 16 | 31 / 26 | 43 / 41 | 92 / 83 | **Missed** |
| Time of a decision at most 1.5 × | | | | 1.02 × | Met |

**Not adopted.** Changes of mind rose 1.13 × in 2024, 1.19 × in 2025 and 1.108 × pooled. The counts are small, so this may be chance,
but the limit was set beforehand and is not loosened afterwards. The setting (`FRESHNESS` in `apex.models.overtake`) stays off, the registered
model stays `overtake` v2 and the engine version stays 2; with it off every number is identical (decision S10).

**So the fault remains.** Chances that depend on a car passing on fresh tyres are somewhat too low, in decisions, undercuts and ghosts.

A first whole-race score was thrown away: a clash of names in the scoring script compared today's planner with itself. A first ghost
score was thrown away too, because it had loaded the registered model.

Scripts and raw results: `data/reports/m38/` (local).

## Rivals react on the lap a safety car comes out (Milestone 40)

**The fault.** Rivals follow the stop policy, which gives a much higher chance of stopping on the first lap of a safety car or VSC than on
later ones. A simulation that starts on the very lap it came out took that lap for a later one, so rivals stopped too rarely. This is the
moment advice matters most. A race state now says whether the neutralisation has just come out (`RaceState.neutral_first`): only if the track was
green when the deciding car last crossed the line and is neutral now. Our own car's planned stops do not change. The switch is `NEUTRAL_FIRST`
(decision S11).

Targets were frozen before scoring. The first two were known to pass from exploring the fault, and all seasons were already seen, so only the
other targets are a real test.

**Realism**, cars on the lap a safety car or VSC came out, 2024–2026 (370 under a safety car, 558 under a VSC, 35 races):

| | Real | Before | Now | |
|---|---|---|---|---|
| Rivals stopping within three laps, safety car 2024 | 45.2 % | 25.1 % | 37.1 % | |
| 2025 | 57.7 % | 22.7 % | 40.2 % | |
| 2026 | 42.9 % | 22.2 % | 48.6 % | |
| All | 47.6 % | 23.0 % | 43.6 % | **Met** |
| The same, VSC, all | 29.6 % | 19.6 % | 25.0 % | **Met** |
| Places lost five laps after a safety-car stop (168 cars) | 0.51 | 1.43 | 0.60 | **Met** |

Not everything got closer: under a VSC in 2025 the share was already too high and rose further (22.4 % real, 31.0 % before, 33.7 % now), and cars that
stay out under a safety car gain a little too many places (1.06 real, 1.08 before, 1.30 now).

**Advice.** Points, now minus before, judged in the replay that decides again (Milestone 39), 90 % interval resampling whole races:

| Target | 2024 | 2025 | 2026 | Pooled | |
|---|---|---|---|---|---|
| One decision: pooled at least −0.02, each season −0.05, interval above −0.05 | −0.015 [−0.034, 0.000] | +0.008 [−0.006, +0.033] | +0.003 [−0.004, +0.010] | +0.001 [−0.006, +0.008] | **Met** |
| The same, corrected tyre age | −0.009 [−0.024, +0.004] | +0.004 [−0.009, +0.025] | +0.002 [−0.005, +0.009] | +0.001 [−0.005, +0.007] | **Met** |
| Whole races: at most 0.05 points per lap worse | 0.000 | 0.000 | −0.003 [−0.010, 0.000] | −0.001 [−0.003, 0.000] | **Met** |
| Whole races: changes of mind, now / before (limit 1.10 × pooled) | 16 / 16 | 26 / 26 | 42 / 41 | 84 / 83 | **Met** |

Decisions at the end of a lap are identical with the switch off and on (38 recomputed), and one decision takes the same time (ratio 1.00, eight
decisions of 2024, three runs each). Every target was met, so the correction is **on** and the simulator engine is version 3.

**What this does not show.** The advice did not get better: only 52 of 928 answers changed, and 3 of 3,103 laps through whole races. The gain is a
more realistic simulator. For single seasons, changes of mind were allowed the larger of 1.10 × and three more, a looser limit than in Milestone 39.
Nine cars could not be driven to the end because they had retired in the replay; they count as no difference, and leaving them out changes nothing.
Ghosts in the world that knows only what was known then use the same correction when they start on such a lap; they were not scored again.

**Stops on nearly new tyres** (measured only, nothing was built). The planner stops 79.7 % of cars under a new safety car, teams 47.6 %; the
correction only lowers it to 76.5 %. More than half of the extra stops are cars on tyres at most five laps old. The planner's stop
against its best plan that stays out, both driven in the replay:

| Cars the planner stops | Cars (races) | Points gained by stopping | Corrected tyre age |
|---|---|---|---|
| Tyres older than 5 laps | 193 (13) | +3.22 [+2.00, +4.87] | +3.43 [+2.18, +5.08] |
| Tyres at most 5 laps old | 72 (14) | −0.23 [−0.76, +0.29] | −0.16 [−0.67, +0.36] |
| – safety car by lap 8 | 34 (5) | +0.39 [0.00, +0.67] | +0.44 [0.00, +0.73] |
| – safety car later | 38 (9) | −0.79 [−1.27, −0.16] | −0.69 [−1.10, −0.04] |

With older tyres the stop is clearly right in the replay. On nearly new tyres it gains nothing overall, and looks like a mistake once the first laps are
over. The split by lap was made after seeing the results, on few cars, so it is a lead to test and not a finding.

Scripts and raw results: `data/reports/m40/` (local).

## Using it

```powershell
.\.venv\Scripts\apex simulate race --event 2025-05 --strategies assumed
.\.venv\Scripts\apex simulate race --event 2025-05 --strategies actual --deterministic
.\.venv\Scripts\apex simulate evaluate
```

`simulate race` uses the latest registered models, a calibration on the seasons
before the event and the spread factor 0.5 chosen on 2023–2024 (`--pace-sd-scale`
overrides it). It prints each car's mean position, 10–90 % range and
win/podium/top-10/DNF chances. It stores the run as a `strategy.scenario`:
PREDICTED for assumed strategies, ACTUAL for the real ones (known only after the
race). It also stores a `strategy.simulation_run` with model versions, seed, setup
hash and summary. Registered models may have been trained on seasons that include
the race; the run's assumptions say so. `simulate evaluate` takes about 4 minutes.

## Limitations

* **Dry races only.** Rain, crossover laps and wet tyres are not simulated, and wet
  races are left out of the reproduction.
* **Pre-race models only.** The M01 tyre and M02 pace models enter with live
  re-simulation (Milestone 13). Wear here is the practice prior: linear in tyre age,
  with no cliff.
* **Assumed strategies are one plan for every car.** Only the timing of stops
  varies. The number of stops and the compound order do not, and teams do not react
  to each other or to safety cars. The optional rule that pits under a safety car
  when a stop is near (`sc_pit_window`) is off by default.
* **Passing** uses the overtaking curve fitted on clean laps; traffic after a stop
  is resolved only through the car directly ahead.
* **Retirements** are a constant rate, the same for every car; lap-1 retirements
  come from the start model.
* **The grid** is the OpenF1 starting grid. Whether it includes grid penalties is
  not documented; pit-lane starts are not modelled.
* **Race distance** is the distance the winner covered, so races shortened by red
  flags are simulated at their shortened length.

## Reproducing

```powershell
.\.venv\Scripts\apex models start train
.\.venv\Scripts\apex simulate evaluate
```

`start` v1 carries a `-dirty` code version: it was trained from uncommitted code
before the Milestone 12 commit.
