# Model card: race simulator and start model (Milestone 12)

The race simulator (`apex.simulation`) plays a whole race forward many times. Every
number below comes from `apex simulate evaluate`, which reproduces the 2025 season
with every component fitted on 2023–2024 only. Decisions S1–S7 in the architecture
record the design. The start model is registered as `start` v1
(`apex models start train`).

**In short:** with the strategies the cars really used, the simulator ranks
finishers better than the grid order or the race-pace prior. Before the race, with
every car on the circuit's usual plan, it still beats the grid. Its 50 % intervals
are too narrow in both settings (43 % and 37 % of results), so the declared ±5-point
coverage target is missed. Several fixes were made after seeing 2025 results (see
*How honest is the 2025 test*), so the 2025 numbers are somewhat optimistic.

> **Corrected in Milestone 13 (engine version 2).** Version 1 wrongly held cars up
> behind a car in the pit lane. The random time lost that way widened the
> intervals, so the original coverage (51.3 % and 56.3 % at 50 %) looked better than
> it was. All reproduction numbers below are from the corrected engine.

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
| Known strategies | **0.1114** | **2.84** | **0.690** | 0.430 | 0.768 | **0.0321** | 0.0638 | **0.1554** |
| Assumed strategies (pre-race) | 0.1184 | 3.06 | 0.661 | 0.372 | 0.764 | 0.0344 | **0.0637** | 0.1671 |
| Grid order | 0.1244 | 3.22 | 0.665 | 0.506 | 0.759 | 0.0340 | 0.0663 | 0.1633 |
| Pace-prior order | 0.1298 | 3.39 | 0.634 | 0.482 | 0.745 | 0.0378 | 0.0732 | 0.1737 |

| Declared target | Result |
|---|---|
| Beat both baselines on MAE and RPS with known strategies | **Met** (RPS 0.1114 vs 0.1244 / 0.1298; MAE 2.84 vs 3.22 / 3.39) |
| Beat the grid in the pre-race setting | **Met** (RPS 0.1184 vs 0.1244; MAE 3.06 vs 3.22) |
| Interval coverage within ±5 points | **Missed** at 50 % (43.0 % known, 37.2 % before the race); met at 80 % (76.8 %, 76.4 %) |
| 2,000 iterations × 20 cars × ~60 laps under 5 s | **Met**: 0.39 s for 56 laps on the development machine |

**Safety cars.** Simulated chance of at least one SC or VSC: 0.60 a race against
0.71 observed in 2025 (0.63 in 2023–2024). SCs per race: 0.58 against 0.57.
VSCs per race: 0.38 against 0.52. The Brier score of "any neutralisation" is 0.202,
against 0.211 for the 2023–2024 rate, which 2025 exceeded.

**Winner's race time.** The median error is −50 s (simulated races too fast) and
the median absolute error 114 s. Stored race times include red-flag suspensions,
which are not simulated. No target was declared for this.

## How honest is the 2025 test

The car-pace spread factor was chosen on 2024, with components fitted on 2023 only,
by RPS with known strategies. The grid 0.25 / 0.5 / 0.75 / 1.0 gave 0.0938 / 0.0940
/ 0.0947 / 0.0963. The smallest value won, at the edge of the grid, and the
difference to 0.5 is negligible. 2025 was not used for that choice.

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
   (engine version 2). Pre-race RPS went from 0.1136 to 0.1184. The spread was not
   retuned; widening it needs its own calibration step.

## Using it

```powershell
.\.venv\Scripts\apex simulate race --event 2025-05 --strategies assumed
.\.venv\Scripts\apex simulate race --event 2025-05 --strategies actual --deterministic
.\.venv\Scripts\apex simulate evaluate
```

`simulate race` uses the latest registered models, a calibration on the seasons
before the event and the spread factor 0.25 chosen on 2024 (`--pace-sd-scale`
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
