# Season check: is APEX still right in 2026?

Milestone 21, decisions N1 and N2. All models were trained on 2023–2025 (pit losses from 2018).
2026 brought new cars, engines and tyres. This page asks two things: how accurate the unchanged
models are, and whether learning from the new season's races helps.

## 1. How it is tested

* **Development:** races 1–11 of 2026. Ways to adapt were compared here.
* **Final test:** races 12–23, run once, after section 2 was written.
* Races are predicted in order. A prediction for race *n* uses the earlier seasons and, if the
  model is adapted, races 1 to *n*−1 of 2026; nothing later is loaded.
* Each race counts the same. Differences are paired by race, with 90 % intervals over races.

Ways compared for each model:

| Way | Meaning |
|---|---|
| `old` | Unchanged all season |
| `refit` | Trained again before every race with the 2026 races so far |
| `weighted_3`, `weighted_10` | The same, each 2026 race counted 3 or 10 times |
| `shifted` | The old model, corrected by its mean error so far |

**Rule for choosing** (fixed on 2025, before any 2026 result): start with `old`; a later way in
the table replaces the choice so far only if its mean loss is at least 0.5 % lower **and** it is
better in more than half of the races.

## 2. Frozen design

Written 2026-12-17 14:27 UTC, before races 12–23 were scored.

| Model | Way | Used by the planner |
|---|---|---|
| `tyre` | old | no (the planner fits its own curve) |
| `pace` | weighted_3 | no |
| `stop_policy` | old | yes |
| `response` | refit | yes |
| `safety_car` | weighted_10 | yes |
| `overtake` | shifted | yes |
| `pit_loss` | old | yes |
| `start` | weighted_10 | yes |
| `practice_pace` | weighted_3 | yes |
| `practice_wear` | weighted_3 | yes |

The adapted planner uses exactly these models; its tyre curve, pace window and calibration are
fitted again before each race. It is compared with the planner fitted on 2023–2025 only.

**What happens with the result:**

1. An adapted model is registered only if its mean loss on races 12–23 is not higher than the
   old model's.
2. The planner's adapted models are registered only if the planner with them is no worse: mean
   error of its position forecasts during the race at most 1 % higher, and mean simulated points
   of its advice at most 0.05 lower. Otherwise the planner keeps all its old models.
3. Nothing else is changed after seeing the result.

**Targets** (approved 2026-12-17): every session loaded or its gap reported; no prediction uses
a later race; tyre and pace beat the simple models (`global_linear`, `persistence`); adapted no
worse than old; 80 % intervals hold 75–85 % of the results; advice better than the circuit's
usual plan in simulation. A missed target is reported as missed.

**Seen before the freeze:** race-control messages, lap times and pit records of races 12–23
were inspected to repair the data faults in section 3. No model was scored on them.

Scoring code (SHA-256 over every Python file under `src/apex`, first 16 digits): `f909a4eaba7ba208`.

## 3. Data faults that 2026 revealed

| 2026 change | Effect before the fix | Fix |
|---|---|---|
| `VSC DEPLOYED` instead of `VIRTUAL SAFETY CAR DEPLOYED` | None of 56 virtual safety cars recognised | Wordings in one place, `apex.domain.safety_car_messages` |
| Red flags in races only as text, without flag and scope | 4 red flags missed | Recognised from the text |
| `SAFETY CAR LIGHTS ON`, `STANDING START`, `EXTRA FORMATION LAP` at restarts | Laps to the grid counted as racing laps | Track status held for 3 minutes |
| Race 1: 10 of 26 pit stops with the number of another lap | Wrong tyres and in-laps | Lap taken from the time of the stop, `apex.domain.pit_laps`, reported as `pit_lap_corrected` |

A safety-car message in unknown words is now reported (`unknown_safety_car_message`). The first
development run was made on the faulty data and is void.

One fault was older: when equally many cars had crossed the line under two track statuses, one
of the two was picked at random, so equal runs could differ (4 of 248 decisions on races 1–11).
A tie now goes to the latest status, and repeated runs are identical.

## 4. Final test: races 12–23

Run once on 2026-12-17/18 with the frozen design (code `f909a4eaba7ba208`). Reports:
`data/reports/season_2026_final_{models,strategy,drift}.json`. Race 20 was wet and race 16's
race had rain: neither has a dry race to score the lap-time models on, and the practice models
have no race pace to compare with there. Each race counts the same.

### Models

| Model | Loss | Simple model | Old | Adapted (frozen way) | Adapted − old, 90 % | 80 % range holds (old / adapted) |
|---|---|---|---|---|---|---|
| `tyre` | MAE (s) | `global_linear` 1.120 | **1.112** | (old) | | 72.9 % |
| `pace` | MAE (s) | `persistence` 0.590 | 0.522 | **0.510** (`weighted_3`) | −0.012 [−0.019, −0.005] | 75.6 % / 78.2 % |
| `stop_policy` | log loss | rate 0.126 | **0.114** | (old) | | |
| `response` | log loss | rate 0.449 | **0.375** | 0.379 (`refit`) | +0.005 [−0.001, +0.011] | |
| `safety_car` | log loss | **constant 0.139** | 0.149 | 0.145 (`weighted_10`) | −0.004 [−0.008, +0.000] | |
| `overtake` | log loss | circuit 0.284 | **0.204** | 0.205 (`shifted`) | +0.001 [−0.004, +0.006] | |
| `pit_loss` | MAE (s) | global 9.15 | **8.83** | (old) | | 61.4 % |
| `start` | RPS | bucket 0.0621 | 0.0618 | **0.0615** (`weighted_10`) | −0.0004 [−0.0016, +0.0009] | 81.3 % / 85.6 % |
| `practice_pace` | MAE (s) | form 0.384 | **0.335** | 0.345 (`weighted_3`) | +0.010 [−0.008, +0.027] | 73.6 % / 75.6 % |
| `practice_wear` | MAE (s/lap) | circuit 0.0333 | 0.0266 | **0.0261** (`weighted_3`) | −0.0005 [−0.0018, +0.0009] | 66.7 % / 81.7 % |

The `tyre` row tests the linear tyre curve of `tyre` v4, the model that was registered when the
design was frozen. `tyre` v5 (boosted trees, registered later the same day by the tyre-stint
work) was not part of this test; on 2025 its error is 0.820 s against 0.801 s for the linear v4.

### Planner

| Measure | Old planner | Adapted planner | Adapted − old, 90 % |
|---|---|---|---|
| Finishing positions from the grid, MAE (10 dry races) | 2.70 | 2.72 | +0.02 [−0.01, +0.05] |
| Their 80 % ranges hold | 78.6 % | 81.4 % | |
| Grid order as the forecast, MAE | 3.20 | 3.20 | |
| Position forecasts during the race, MAE (44 points) | 1.982 | 1.966 | −0.017 [−0.040, +0.011] |
| Undercut chance, Brier (50 attempts) | 0.1906 | 0.1897 | −0.0009 [−0.0032, +0.0007] |
| Simulated points of the advice (217 decisions) | 8.158 | 8.204 | +0.047 [−0.100, +0.169] |
| Advice against the circuit's usual plan, points | −0.112 [−0.79, +0.73] | −0.065 [−0.74, +0.77] | |
| … at stops on the plan (141) | +0.31 | +0.31 | |
| … under safety car or VSC (76) | −0.90 | −0.77 | |

Pit decisions at Qatar (race 22) were not scored: stints were limited to 27 laps there, a rule
the simulator does not know. Decision outcomes are simulated in a replay world (HYPOTHETICAL).

### What the rules registered

Rule 2 is met: the adapted planner's forecasts were 0.8 % better and its advice 0.047 points
better. Rule 1 then decides each model.

| Model | Result | Registered |
|---|---|---|
| `pace` | adapted better | `pace` v4 with `anomaly` v4, 2026 races counted 3 times |
| `safety_car` | adapted better (still worse than the constant rate) | `safety_car` v2, 2026 races counted 10 times |
| `start` | adapted better | `start` v2, 2026 races counted 10 times |
| `practice_wear` | adapted better | `practice` v4: the pace prior of `practice` v3 with the adapted wear prior |
| `response`, `overtake`, `practice_pace` | adapted worse | none, the old versions stay |
| `tyre`, `stop_policy`, `pit_loss` | old was chosen | none |

`apex season register` applies both rules to the two reports and fits the models that pass on
every race up to race 23. The combination registered (old response, overtaking and practice pace
with the adapted rest) was not itself tested as a planner. The pace model is fitted through the
normal pace training; copies of a 2026 race are kept in one calibration fold.

### Drift after race 23

Warnings for 5 of 10 models: `safety_car` (no better than the constant rate), `overtake`,
`pit_loss` (11.1 s error against 4.3 s in 2025), `start` and `practice_wear` (less accurate than
in 2025). The warnings for the race models came back after most races from race 12 on.

### Targets

| Target | Result |
|---|---|
| Every session loaded or its gap reported | Met: 115 sessions; reported gaps are the 10 sessions of the cancelled Bahrain and Jeddah races, 1 result row (position `RT`) and 2 pit stops of an unknown car |
| No prediction uses a later race | Met: data cut off before each race; the cut-off is tested |
| Tyre and pace beat the simple models | Met, narrowly for tyre (1.112 s against 1.120 s) |
| Adapted no worse than old | Met by what is registered; 3 adapted models were worse and are not registered |
| 80 % ranges hold 75–85 % | Missed for `tyre` (72.9 %), `pit_loss` (61.4 %) and old `practice_wear` (66.7 %, adapted 81.7 %); met for pace, start, practice pace and the planner's finishing positions |
| Advice better than the circuit's usual plan | **Missed**: −0.11 points (old) and −0.07 (adapted); on races 1–11 it was +0.74 and +0.81. The advice loses at stops under safety car or VSC |

### Limits

* Twelve races are few: most differences between old and adapted lie inside their intervals.
* Race times are not reproduced when a race was stopped under a red flag (known limit).
* Pit losses in 2026 differ much from earlier seasons; the model was not adapted (`old` was
  chosen on races 1–11) and its error grew. A new pit-loss model is left for a later milestone.
