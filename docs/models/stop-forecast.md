# More honest forecasts of rival stops (Milestone 27)

The stop policy gives the chance that a car stops on a lap. The rival view rolls it forward and shifts it
by the stops of the race so far; the planner's simulation uses it unshifted. On 2025 the rival view was
honest up to 50 % but far too sure above (59 % said, 15 % real, 86 cases, stops within 3 laps), and on
the first lap of a safety car the policy said 34 % where 54 % stopped.

## 1. Rules, fixed on 2026-12-20 before any run

**First lap of a neutralisation (`first`).** The terms for tyre age, fresh tyres, late race and an open
two-compound rule get their own values on the first lap of a safety car or VSC. Now they share them with
the later laps.

**Corrections of the log-odds `z`,** fitted on stop chances of races left out in five folds of the
training seasons:

| Version | Corrected log-odds |
|---|---|
| `present` | z |
| `calibrated` | a + b·z |
| `patient` | a + z − c·log(1 + H), c ≥ 0 |
| `both` | a + b·z − c·log(1 + H), c ≥ 0 |

`H` is the sum of the policy's own green-lap stop hazards since the tyres were fitted, as if every lap had
been green. A car that has already passed many laps on which it was expected to stop has shown that it
waits, so its chance falls. `H` depends only on compound, stops, open rule, tyre age and lap, so the
simulator can use it too. The shift by the race so far is kept for every version.

**Choosing, on 2023 and 2024 only,** each predicted from the other.

1. `first` is taken if the log loss of stopping on first laps of neutralisations is at least 0.5 % lower
   and lower in more than half of the races that have them.
2. Then, with that choice, the corrections in the order of the table: a later one replaces the one chosen
   so far if the mean of the log losses for a stop within 3 and within 5 laps is at least 0.5 % lower and
   lower in more than half of the races.

**If neither step changes anything, the milestone stops.**

**Final score, once.** 2025 (from 2023–2024) and 2026 races 12–23 (from 2023–2025):

| Target | Needed in 2025 and in 2026 |
|---|---|
| T1 Accuracy | log loss within 3 and within 5 laps both below `present` |
| T2 Chances over 30 % | mean forecast and real share at most 10 points apart, within 3 and within 5 laps |
| T3 First lap of a safety car | mean chance and real share at most 10 points apart |
| T4 Pit advice with the new forecast in the planner | at most 0.05 points per decision below the present planner (corrected judging world, decision N12) |

T1 to T3 decide on the rival view. The planner also needs T4. All forecasts include the shift by the race
so far; `present` for T4 is the planner as it is, without it.

**Undercut-threat alerts.** Only if T1 to T3 hold. The thresholds are chosen again on 2023–2024 with the
rule of Milestone 19. If a pair reaches 1.5 times the usual rate in both seasons, it is scored once on 2025
and 2026 and the alerts are switched on only if it reaches 1.5 there too.

**Known weaknesses.** Both final seasons were scored before. Forecasts above 50 % and first laps of
safety cars are rare, and car-laps of one race depend on each other.

## 2. Choice on 2023–2024: nothing qualified

`apex competitors stop-versions`, each season forecast from the other. Log loss, lower is better.

| Step | Version | Present | New | Change | Better in | Takes over |
|---|---|---|---|---|---|---|
| 1 | `first` | 0.3862 | 0.3799 | −1.7 % | 41 % of 17 races | no |
| 2 | `calibrated` | 0.2968 | 0.3023 | +1.9 % | 28 % of 36 races | no |
| 2 | `patient` | 0.2968 | 0.3020 | +1.8 % | 33 % | no |
| 2 | `both` | 0.2968 | 0.3019 | +1.7 % | 22 % | no |

**Missed**: every correction is worse than the present forecast; the best is 1.7 % worse. By the rule
the milestone stops: no final score, no alert retest, nothing adopted.

The present forecast was honest here: over 30 %, stops within 3 laps, 39 % said and 38 % real (2,293
forecasts); within 5 laps 45 % and 44 %. The corrections made it too cautious (36–37 % said, 43–49 % real).

## 3. Why 2025 looked far too sure (checked after the choice)

Described on the stored 2025 scores; nothing was chosen with it.

58 of the 86 forecasts above 50 % come from two races whose tyre data are faulty:

* **Belgium 2025 (43 forecasts, 0 % real).** The source gives all 20 cars intermediates on lap 1 only and
  a dry tyre from lap 2, though they stopped for dry tyres around lap 12 and lap times (about 125 s, then
  109 s) point to intermediates until then. Our stop rows begin at lap 2, so `need` (the two-compound rule
  is still open) stays true to the flag, although a car that has used intermediates no longer has to change
  compound. The model kept expecting a compulsory stop. The race also passed as dry. The live snapshot
  (`compound_rule_met`) is built from the same rows and misses them too, so live advice, replay and the
  planner also treated the rule as open (correction, 2026-12-22; it said the opposite in `fdf246c`).
  Since Milestone 28 the race counts as doubtful and is left out of the stop rows
  ([`close-racing.md`](close-racing.md)).
* **Miami 2025 (15 forecasts, 7 % real).** Laps 2–24 are missing in the source and the stints do not fit
  the recorded stops.

| 2025, stops within 3 laps | All races | Without these two |
|---|---|---|
| Rival view, over 30 % | 38 % said, 32 % real | 36 % said, 37 % real |
| Rival view, over 50 % | 59 % said, 15 % real (86) | 57 % said, 43 % real (28) |
| Planner's version, over 30 % | 40 % said, 29 % real | 40 % said, 31 % real |
| Undercut alerts (Milestone 19) | 0.68 times the usual rate | 0.68 times |

So the rival view's overconfidence was mostly bad tyre data. Two faults remain:

* The **undercut alerts** failed for another reason, not yet known.
* The **planner's version**, which does not learn from the race, still expects too many stops in 2025. It
  is the same model as the rival view without the race's own shift; Milestone 15 found that adding the
  shift changed no decisions.

On first laps of a safety car in 2025 the real share runs from 11 % to 94 % between seven races, so 34 %
against 54 % is weak evidence of a fault; on 2023–2024 it was 38 % said and 38 % real.

**Not changed:** the stop rows, the Belgium data and the registered models.

## 4. Follow-up (2026-12-22): where the wet tyre is lost, and why the alerts fail

Descriptive checks on stored data; nothing was changed or chosen with them.

**Wet tyres on lap 1.** Lap features start at lap 2, and neither the race-state engine nor the features keep
the tyres a car has used. A wet-weather tyre run only on lap 1 is therefore lost for the stop rows and the
live snapshot. In the stint table this happens in six races; four count as wet and are left out anyway.
The two dry ones are Belgium 2025 (20 cars) and 2026 race 16 (12 cars). A fix needs that history in the race
state, a new lap-feature version rebuilt for all seasons, and the stop rows and snapshot reading it.

**Undercut alerts.** An alert needs a rival's undercut chance of at least 80 %. In 2025 such moments have the
rival on average 0.17 s behind (all moments: 2.4 s), so the alert picks cars racing ours on track, not cars
about to stop. There the rival stopped within 3 laps in 11 % of moments where the forecast said at least
10 % (mean forecast 20 %); elsewhere it was 15 % against 19 %. The stop model has no term for how close a car
is to the one ahead. Over all green car-laps, each season forecast from the others:

| Season | Real ÷ forecast stops, within 2 s behind | More than 2 s | Races where close cars stop relatively less |
|---|---|---|---|
| 2023 | 0.80 | 1.09 | 87 % of 15 |
| 2024 | 0.66 | 0.66 | 57 % of 21 |
| 2025 | 0.59 | 0.66 | 77 % of 22 |

Cars close behind another stop less than forecast in 2023 and 2025, not in 2024. A gap term could help both
the forecast and the alerts; it would have to be tested like any other change.

## 5. Rivals on nearly new tyres (Milestone 41)

**The fault.** Rivals on tyres at most five laps old hardly ever stop when a safety car comes out, but the policy lets them. Stops within three
laps of a new safety car, 2024–2026: real 5.7 % of 141 cars, simulated 22.9 %. With tyres 6–10 laps old it is the opposite: 78.8 % of 66 against 35.4 %.

**The trial.** Two terms (`StopPolicy.new_set`): tyres at most five laps old on the first lap of a safety car, and on that of a VSC. Everything was fitted
together again on the seasons before each scored one. All seasons were already seen, and the first target was known to pass from exploring the fault. Targets were
frozen before scoring.

| Target | 2024 | 2025 | 2026 | Pooled | |
|---|---|---|---|---|---|
| Log loss, first safety-car laps: lower in each season and most races | 0.451 → 0.395 | 0.963 → 0.855 | 0.580 → 0.534 | −9.9 %, 18 of 24 races | **Met** |
| First VSC laps: at most 1 % higher | −3.5 % | +1.0 % | +0.5 % | +0.2 % | **Met** |
| Later safety-car and VSC laps: at most 1 % higher | +1.6 % | −0.1 % | +2.1 % | +1.55 % | **Missed** |
| All laps: at most 1 % higher | −0.2 % | −0.7 % | −0.3 % | −0.4 % | **Met** |
| Rival view, stops within 3 and 5 laps: at most 0.5 % higher | −0.1 %, −0.1 % | −0.1 %, 0.0 % | −0.1 %, −0.2 % | −0.1 %, −0.1 % | **Met** |

Simulated stops within three laps of a new safety car:

| Tyre age | Cars | Real | Today | With the terms | |
|---|---|---|---|---|---|
| At most 5 laps | 141 | 5.7 % | 22.9 % | 10.1 % | **Met** |
| 6–10 laps | 66 | 78.8 % | 35.4 % | 43.4 % | **Met** |
| All, at most 2 points further from real | 370 | 47.6 % | 43.6 % | 41.9 % | **Met** |

One target missed, so the terms are **off** (`NEW_SET = False`) and `stop_policy` v3 stays the default. The targets on advice (single decisions, whole races) and on
decision time were not scored, because they could no longer change the verdict. With the terms off, 38 decisions recomputed as a check are identical.

**Why the later laps got worse** (checked after scoring). They share terms with the first laps, "fresh tyres" above all. Once the new terms explain the first laps, the shared
ones shift. Nearly all of the loss comes from one race (2026-06: 7.0 of 7.6 units of log loss), where 28 stops came on later safety-car laps, 22 of them on tyres more than ten laps old.

**Leads, not findings.** Keeping the present policy as it is and correcting only first neutralised laps on top of it cannot change any other lap. Tried once after scoring,
it lowers the log loss of first safety-car laps by 11 % (0.659 → 0.587) with first VSC laps unchanged. It was chosen after seeing the results, so it needs its own frozen test.

**The planner's own stops on nearly new tyres** are not caused by this fault: in the 67 cases that count in Milestone 40, it stops 58 cars today and 62 with the terms. In 2026-19 (14 of the
25 later cases in the top 16) the 20-lap limit on softs forbids staying out to the flag, which the planner itself rates higher. The other 11 cars are spread over six races, too
few to fit a rule.

Scripts and raw results: `data/reports/m41/` (local). The terms and their switch were removed in Milestone 42.

## 6. Correcting first safety-car laps only (Milestone 42)

**The trial.** The stop policy is fitted exactly as before. Then two shifts of the log-odds are fitted on first safety-car laps, one for tyres at most five laps old and one
for older ones (`StopPolicy.sc_shift`). No other lap can change. It was to be adopted only if every target frozen before scoring held. All seasons were already seen, and the first
target was known to pass from Milestone 41's lead.

| Target | Result | |
|---|---|---|
| Log loss, first safety-car laps: lower in each season and most races | 0.660 → 0.587 (−11.0 %), 17 of 24 races | **Met** |
| Every other lap identical; rival view within 3 and 5 laps at most 0.5 % higher | identical; −0.05 %, −0.02 % | **Met** |
| Simulated stops under a new safety car, tyres 0–5 and 6–10 laps old closer to real | 22.9 → 8.2 % (real 5.7), 35.4 → 46.3 % (real 78.8) | **Met** |
| The same for all cars, at most 2 points further from real | 43.6 → 42.9 % (real 47.6) | **Met** |
| Switched off: identical; one decision at most 1.1 × the time | 38 decisions identical; 0.97 × | **Met** |
| Single decisions: average at least −0.02 points, each season −0.05, lower end of the 90 % interval above −0.05 | averages +0.002 to +0.005, worst season −0.004, lowest end −0.006 | **Met** |
| Whole races, one car in each of 62: at most 0.05 points per lap worse, pooled and each season | −0.007 [−0.021, +0.006]; 2024 −0.008, 2025 −0.002, 2026 −0.012 | **Met** |
| Changes of mind through whole races: at most 1.10 × pooled, each season 1.10 × or 3 more | 88 against 84; 16 / 16, 29 / 26, 43 / 42 | **Met** |
| All tests pass | 1,273 passed, 2 skipped (no local MQTT server) | **Met** |

All targets were met, so the correction is **on** (`SC_SHIFT = True`) and registered as `stop_policy` v4, with the rows and the other coefficients of v3. Changes of mind in
2025 were exactly at their limit.

**What it does not show.** The advice is not better: 123 of 1,915 single decisions changed, and all intervals include zero. The gain is in the forecast and in how rivals behave in
the simulator. Those on tyres 6–10 laps old still stop too rarely (46.3 % against 78.8 %).

**A fault found by the tests.** With no car in one of the two groups the fit had no solution and failed. A group without both cars that stopped and cars that did not is now left
unshifted. The values for all training seasons used in scoring are exactly the same as before the fix.

Scripts and raw results: `data/reports/m42/` (local).
