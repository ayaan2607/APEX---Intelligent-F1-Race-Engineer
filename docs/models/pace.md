# Model card: pace model (M02), version 3

> **2026 season (Milestone 21):** `pace` v4 (2026-12-18) is the same model fitted again on 2023–2026, each 2026 race counted 3 times; it is now loaded by default. Counted that way before each race, it was 0.012 s more accurate than v3's specification on races 12–23 of 2026 (0.510 against 0.522 s), and its 80 % ranges held 78.2 %. The numbers below are those of v3. See [`season-check.md`](season-check.md).

Registered as `ml.model_version` `pace` v3 (2026-12-17), trained on feature set `lap`
v4. Every number below comes from `data/models/pace/v3/evaluation.json`, produced by
`apex models pace train`, unless it says otherwise. Version 2 learned tyres dated one lap
early in nine races (see [below](#version-3-against-version-2)). Version 1 also learned from some pit
in-laps (see [below](#version-2-against-version-1)).

## What it predicts

* **Next lap:** the time of a car's next lap, predicted when the previous lap ends,
  as a full predictive distribution (21 quantiles, 2.5 % to 97.5 %). It assumes the
  lap runs under green and is not a pit lap; laps behind a safety car and pit laps
  belong to the Milestone 10 models.
* **Pace advantage:** the difference between two cars' tyre- and fuel-corrected
  pace, with 80 % and 95 % intervals.

Interface (`apex.models.protocols.PaceModel`): `next_lap(PaceQuery)` returns a
`PaceForecast`; `pace_advantage(circuit, history_a, history_b)` returns a
`PaceAdvantage`.

## Data

The same laps as the tyre model: dry races 2023–2025, 63 races at 24 circuits, 61,162
clean laps (7,824 laps of wet races and 6,779 laps that were not clean left out). A
lap can be predicted once the car has an earlier clean lap in the race: 38,779 laps
scored in 2023–2024 and 21,163 in 2025.

## Model

Built from the car's own earlier clean laps (never the lap itself, never later
laps):

1. **Tyre adjustment.** The tyre model (circuit-shrunk linear, refitted inside every
   training split) gives each lap a value `m` for tyre age, fuel and track
   evolution, warm-up, temperature and traffic. `r = y − m` is corrected pace.
2. **Reference:** median `r` over the last 3 clean laps of the stint, or of the race
   on the first clean lap of a stint.
3. **Linear correction** (Huber-fitted):

   | Term | Estimate |
   |---|---|
   | Race-wide median minus stint median | 0.97 (the 3-lap race-wide median almost replaces the stint one) |
   | Previous lap's `r` minus the reference (momentum) | 0.48 |
   | First green lap after a neutralisation | +0.47 s |
   | First / second clean lap of a stint | −0.13 / −0.20 s |
   | Car ahead within 1 s / 1–2 s (beyond the tyre model's traffic term) | −0.09 / −0.01 s |

4. **Boosted trees** on the remaining residuals (compound, circuit, lap, tyre age,
   stint lap, track temperature, recent spread and the correction inputs). They beat
   the best linear candidate by 3.3 % in cross-validation, more than the 1 % margin
   required, so they were kept.
5. **Distribution:** a scale model gives each lap a spread from known inputs (the
   car's recent lap-to-lap spread; first laps of a stint, after a neutralisation, in
   traffic). Standardised errors of races outside the fitted model's training data
   set the quantiles (normalised split conformal, decision P3). Laps after a pit stop
   or a safety car get intervals about 2.5 times wider than settled laps.

## Validation

Protocol fixed before results were seen (decision P2): race-grouped 5-fold
cross-validation on 2023–2024 (each fold calibrated on inner race-grouped folds of its
own training races), one forward test on 2025, and leave-one-circuit-out.

### Accuracy (MAE, seconds)

| | Persistence (B0) | B0 plus tyre model (B1) | Linear (C1) | **Pace v3 (boosted)** |
|---|---|---|---|---|
| Cross-validation 2023–2024 | 0.583 | 0.558 | 0.502 | **0.485** |
| Forward test 2025 | 0.459 | 0.429 | – | **0.400** |
| Unseen circuits | 0.539 | 0.514 | – | **0.457** |

Against persistence the model is 17 % better in cross-validation, 13 % on 2025 and
15 % on unseen circuits. The linear model with a 5-lap race window scored 0.520.

### Version 3 against version 2

Version 2 was trained on feature set `lap` v3, in which nine races show the new tyre one lap
before the stop (decision X9). Version 3 reads those stints from the out-lap. The selection
rule picks the same specification.

| MAE (seconds), same laps | v2 | v3 |
|---|---|---|
| Cross-validation 2023–2024 | 0.4849 | 0.4856 |
| – in the six corrected races | 0.4787 | 0.4865 |
| – in all other races | 0.4855 | 0.4855 |
| Forward test 2025 (21,136 laps) | 0.4002 | 0.4004 |
| – in the corrected dry races, 2025-08 and 2025-10 (2,401 laps) | 0.5394 | 0.5392 |

**Accuracy is unchanged**, apart from 0.008 s more error in the six corrected races of
2023–2024. That follows from the tyre model inside, which expects too much wear in Monaco 2024
(see [`tyre.md`](tyre.md)).

### Version 2 against version 1

Version 1 was trained on feature set `lap` v2, in which 44 in-laps of five 2023 races
without pit records passed as clean laps (decision X8). Version 2 removes them, and 80
last laps of cars in those races for which an in-lap cannot be ruled out.

| MAE (seconds) | v1 | v2 |
|---|---|---|
| Cross-validation 2023–2024, each on its own laps | 0.4906 | 0.4849 |
| Cross-validation 2023–2024, on the laps clean in both | 0.4845 | 0.4849 |
| The same, in the five corrected races only (4,256 laps) | 0.3899 | 0.3843 |
| Forward test 2025 (same 21,136 laps) | 0.3995 | 0.4002 |
| Unseen circuits, each on its own laps | 0.4608 | 0.4571 |

**Accuracy is unchanged.** On the same laps the model improves only in the corrected
races, whose laps no longer follow an in-lap in the car's history; elsewhere the
error is about 0.001 s higher, too small to matter (not tested for significance). The lower cross-validation error
comes from no longer scoring in-laps. 95 % intervals are 2 % narrower.

### Calibration (pace v3)

| | Calibration error | 80 % coverage | 95 % coverage | 95 % width |
|---|---|---|---|---|
| Cross-validation | 0.001 | 0.801 | 0.950 | 2.56 s |
| Forward test 2025 | 0.012 | 0.811 | 0.954 | 2.53 s |
| Unseen circuits | 0.009 | 0.801 | 0.950 | 2.45 s |

On 2025 the calibration curve stays within 0.03 of the diagonal at every level (the
largest gap: 68.0 % of laps below the predicted 65 % quantile).

Forward test 2025 by subgroup:

| Subgroup | Laps | MAE B0 | MAE v3 | Bias v3 | Calibration error | 80 % | 95 % |
|---|---|---|---|---|---|---|---|
| All | 21,163 | 0.459 | 0.400 | +0.03 | 0.012 | 0.81 | 0.95 |
| Car ahead within 1 s | 5,390 | 0.589 | 0.505 | 0.00 | 0.012 | 0.81 | 0.96 |
| Clean air | 8,566 | 0.426 | 0.372 | +0.05 | 0.014 | 0.81 | 0.95 |
| First clean lap of a stint | 606 | 1.762 | 1.139 | −0.28 | 0.019 | 0.81 | 0.95 |
| First green lap after a neutralisation | 248 | 1.137 | 1.089 | −0.36 | 0.103 | 0.91 | 0.99 |
| Laps 2–10 | 2,673 | 0.606 | 0.463 | 0.00 | 0.032 | 0.84 | 0.96 |
| Laps 11–40 | 11,093 | 0.423 | 0.381 | 0.00 | 0.013 | 0.82 | 0.96 |
| Laps 41+ | 7,397 | 0.460 | 0.406 | +0.09 | 0.009 | 0.78 | 0.94 |

Bias is actual − predicted.

### Pace advantage (a car and the car ahead at the same lap)

| | Pairs | MAE model | MAE previous lap only | 80 % coverage | 95 % coverage |
|---|---|---|---|---|---|
| Cross-validation | 29,551 | 0.415 s | 0.481 s | 0.800 | 0.950 |
| Forward test 2025 | 16,327 | 0.390 s | 0.436 s | 0.820 | 0.952 |

The intervals are ±0.62 s (80 %) and ±1.18 s (95 %) around the predicted difference:
two cars' corrected pace over the next five laps can only be told apart when they
differ by more than about a second, or by aggregating more laps.

## What the results mean

* The model reliably improves on persistence, most for the first clean lap after a
  stop (B0 MAE 1.76 s, v3 1.14 s on 2025). Fresh-tyre pace is what an undercut
  decision needs, so this subgroup matters most for M04.
* The predictive distribution is well calibrated overall and in most subgroups:
  coverage is within 3 points of nominal everywhere except after neutralisations.
* **The first green lap after a safety car is poorly predicted** (MAE 3.9 s in
  2023–2024, 1.1 s in 2025). In six races the whole field's first green lap was 2–3 s
  slower than its laps before the safety car (cold tyres and brakes, no DRS), in most
  others it was not. The model does not know how long the neutralisation lasted, and
  the 248–397 laps per split are too few to learn it. Its intervals there are very
  wide (about ±7.5 s at 95 %) and over-cover in 2025 (99 %). Treat these forecasts as rough.
* In 2023–2024 the first clean lap after a stop was 1.0 s slower than predicted on
  average; in 2025 0.3 s faster. Out-laps differ by circuit and season (pit exit, tyre
  warm-up); intervals there are wide and still cover.
* Late in races (lap 41+), 80 % coverage is 77–79 %: slightly too narrow.

## Limitations

* **One lap ahead only.** Forecasts further ahead combine this model with the tyre
  model (M01); the simulator (Milestone 12) does that.
* **Green laps only.** No prediction for laps behind a safety car, pit laps or the
  first lap of the race.
* **No fuel-load or engine-mode information.** Their effects show up as spread, not
  as inputs.
* **Driver and team differences** enter only through each car's own earlier laps:
  with one or two clean laps in a race the prediction leans on very little.
* **Compounds are roles, not Pirelli compounds** (as for M01).
* **Pace advantage** is corrected pace; the gap on track also depends on tyres,
  traffic and strategy, which the simulator adds.
* Seasons 2023–2025 only; validate before applying to 2026.

## Reproducing

```powershell
.\.venv\Scripts\apex models pace train
.\.venv\Scripts\apex report models
```

The v3 row records the code version it was built with (`-dirty`: trained from
uncommitted code).
