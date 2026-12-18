# Model card: tyre model (M01), version 5

Registered as `ml.model_version` `tyre` v5 (2026-12-17), trained on feature set `lap`
v4. Every number below comes from `data/models/tyre/v5/evaluation.json`, unless it says
otherwise. Version 5 adds boosted trees to the linear model of version 4 (see
[below](#version-5-against-version-4)). Version 3 learned tyres dated one lap early in nine races (see
[here](#version-4-against-version-3)), version 2 also some pit in-laps (see
[further below](#version-3-against-version-2)). Version 1 was trained on feature set v1, whose track status
let laps behind the safety car at rolling starts pass as clean (decision T6); do not
use it.

**Where it is used:** nowhere in the race strategy. The pace model, the planner and the race
simulation each fit their own linear tyre curve, so this version changes none of their results.

## What it predicts

How a car's lap time changes over the rest of a stint: from tyre wear, fuel burn and
track evolution, warm-up of the first laps of a stint and of the race, track
temperature and traffic. It does **not** predict a driver's absolute pace (M02 does):
the driver-race base pace cancels out of every forecast.

Interface (`apex.models.protocols.DegradationModel`):

* `stint_forecast(query)`: expected lap-time change over the next *n* laps relative
  to the reference lap, with 80 % and 95 % intervals.
* `tyre_delta(circuit, compound, ages, reference_age, track_temp)`: the change from
  tyre age alone (lap number, stint lap and conditions fixed).

## Data

Dry races 2023–2025 (OpenF1 timing, feature set `lap` v4): 63 races at 24 circuits,
61,162 clean laps in 3,068 stints. Left out: 7,824 laps of wet races (at least 5 % of
laps on intermediates or wets) and 6,779 laps that were not clean (not run entirely
under green, pit in- and out-laps, compound changes). Sprints are not used.

Version 5 was trained from the committed code and the files of feature set v4. Feature set v5
(Milestone 21) differs in 2023–2025 in a few laps only: Monaco 2024 laps 3–6, the Miami 2025
sprint and one car in Spain 2025. On its files for 2023–2024 the selection rule picks the same
specification (0.824 against 0.834 s, 1.2 % better).

## Model

Lap time = constant per driver and race + fuel_track·lap + compound offset + wear by
compound (linear plus squared tyre age) + warm-up (stint laps 1–3, race laps 2–3) +
track temperature + traffic (car ahead within 1, 1–2, 2–3 s). Circuit-specific trend,
offsets and wear are shrunk to the season-wide terms (ridge, λ = 1e5); laps are
Huber-weighted (δ = 1 s) so slow laps from mistakes and damage count less. Estimated
within each driver's race: pit stops reset tyre age while laps keep counting, which
separates wear from the fuel-and-track trend.

Boosted trees (300 trees, depth 4, at least 200 laps per leaf, absolute error) then learn what
the linear part leaves over within a driver's race, from tyre age, stint lap, race lap, track
temperature, compound, circuit and traffic.

Selected terms of the linear part (season-wide):

| Term | Estimate |
|---|---|
| Fuel and track evolution | −0.053 s per lap |
| Traffic: car ahead < 1 s / 1–2 s / 2–3 s | +0.45 / +0.20 / +0.09 s |
| Track temperature (within a race) | +0.041 s per °C |
| Race lap 2 / lap 3 | +0.75 / +0.18 s |
| First flying lap of a stint | −0.07 s |

Tyre age alone (`tyre_delta`, mean of the 24 circuits, 35 °C), seconds slower than new:

| Compound | 10 laps | 20 laps | 30 laps |
|---|---|---|---|
| Soft | 0.82 | 1.48 | 2.00 |
| Medium | 0.66 | 1.14 | 1.48 |
| Hard | 0.50 | 0.89 | 1.22 |

Wear is concave: fastest over the first laps of a set, flattening later. The strong
shrinkage chosen by validation leaves circuit curves close to the season-wide ones
(Bahrain hard at 30 laps: 1.83 s; Monaco hard: 1.04 s). Trees can give curves that fall with
age; none of the 72 circuit and compound curves falls by more than 0.01 s within 30 laps.

## Validation

The forecast task: after a stint's first 3 clean laps, predict each later clean lap's
time (the forecast starts from the median of anchor time minus model value).
Conditions are held at the last anchor lap's values. Scored on clean laps only.

Protocol, fixed before results were seen (decision T3):

1. Selection: race-grouped 5-fold cross-validation on 2023–2024, intervals calibrated
   by inner race-grouped folds. Ten specifications were compared; the lowest MAE
   wins, and boosted trees had to beat the best linear model by 1 %. Version 5 follows this
   rule on the corrected laps.
2. Forward test: fitted on 2023–2024, scored once on 2025.
3. Unseen circuits: leave-one-circuit-out over 2023–2025.

Overall MAE (seconds; lower is better):

| | Flat (B0) | Global linear (B1) | Linear (v4) | **Tyre v5** |
|---|---|---|---|---|
| Cross-validation 2023–2024 | 0.876 | 0.878 | 0.841 | **0.830** |
| Forward test 2025 | 0.858 | 0.832 | 0.801 | **0.820** |
| Unseen circuits | 0.869 | 0.858 | 0.835 | **0.832** |

## Version 5 against version 4

Both are trained on the same laps. The rule fixed beforehand (boosted trees must beat the linear
model by 1 % in cross-validation) chose the trees on the corrected laps: 1.3 % better. It was
0.9 % for version 3 and 0.4 % for version 2. The user approved the switch on 2026-12-17.

| Boosted against linear, same laps | Cross-validation 2023–2024 | Forward test 2025 |
|---|---|---|
| MAE | 0.841 → 0.830 s | 0.801 → 0.820 s |
| Difference, 90 % interval over races | −0.011 s (−0.028 to +0.005) | +0.019 s (−0.013 to +0.056) |
| Races in which the trees are better | 23 of 41 | 12 of 22 |

**The trees did worse on 2025, by 2.4 %.** About 85 % of that comes from one race, Japan 2025
(0.66 → 1.01 s). Neither difference is clearly different from zero: the two models are about
equally good. The choice stays, because 2025 is the test season and nothing is chosen on it; the
linear version 4 is kept and can be loaded with `version=4`. Much of the gain in cross-validation
also comes from one race, Monaco 2024; without it the trees are 0.6 % better.

A forecast of 30 laps takes 13 ms instead of 1 ms.

## Version 4 against version 3

Version 3 was trained on feature set `lap` v3, in which nine races show the new tyre one lap
before the stop (decision X9). Version 4 reads those stints from the out-lap. Of the 39,540
clean laps of 2023–2024, 3,235 have another tyre age, and in Monaco 2024 many have another
compound.

| MAE (seconds), same specification, same laps | v3 | v4 |
|---|---|---|
| Cross-validation 2023–2024 | 0.8359 | 0.8414 |
| – in the six corrected races | 1.653 | 1.709 |
| – in all other races | 0.7434 | 0.7432 |
| Forward test 2025 (18,480 laps) | 0.7995 | 0.7997 |
| – in the corrected dry races, 2025-08 and 2025-10 (2,137 laps) | 1.274 | 1.267 |

**The data are right now, but the forecasts are not better.** In cross-validation the
corrected races score 3 % worse, nearly all of it in Monaco 2024 (2.84 to 2.98 s). Drivers
there ran far below the tyres' pace to protect them, which the model does not know. The wrong
compounds happened to hide part of that error. Other races and 2025 did not change. The
season-wide wear curves moved by 0.03 s or less.

## Version 3 against version 2

Version 2 was trained on feature set `lap` v2, in which 44 in-laps of five 2023 races
without pit records passed as clean laps (decision X8). Version 3 removes them, and 80
last laps of cars in those races for which an in-lap cannot be ruled out.

| MAE (seconds) | v2 | v3 |
|---|---|---|
| Cross-validation 2023–2024, each on its own laps | 0.8431 | 0.8359 |
| Cross-validation 2023–2024, on the laps clean in both | 0.8365 | 0.8359 |
| Forward test 2025 (same 18,480 laps) | 0.7998 | 0.7995 |
| Unseen circuits, each on its own laps | 0.8380 | 0.8334 |

**The model itself hardly changed.** Most of the cross-validation gain comes from no
longer scoring in-laps, not from better forecasts: laps are Huber-weighted, so a few slow
ones had little influence on the fit. The season-wide
wear curves moved by 0.02 s or less. Of the circuits checked (Bahrain and Monaco) the
largest change is Bahrain's soft, 0.04 s less wear at 30 laps.

Forward test 2025 by horizon (laps after the last anchor lap):

| Horizon | Laps | MAE B0 | MAE B1 | MAE v5 | Bias v5 | 80 % coverage | 95 % coverage | 95 % width |
|---|---|---|---|---|---|---|---|---|
| 1–5 | 4,689 | 0.623 | 0.618 | 0.606 | −0.02 | 0.81 | 0.93 | 3.3 s |
| 6–10 | 4,147 | 0.730 | 0.730 | 0.701 | −0.13 | 0.81 | 0.95 | 4.0 s |
| 11–20 | 6,068 | 0.913 | 0.905 | 0.863 | −0.20 | 0.80 | 0.95 | 4.5 s |
| 21–30 | 2,583 | 1.144 | 1.050 | 1.097 | −0.39 | 0.83 | 0.94 | 5.5 s |
| 31+ | 1,019 | 1.410 | 1.255 | 1.331 | −0.04 | 0.77 | 0.92 | 7.6 s |
| all | 18,506 | 0.858 | 0.832 | 0.820 | −0.16 | 0.81 | 0.94 | 4.4 s |

Bias is actual − predicted: negative means laps were faster than forecast.

## What the results mean

* The gain over the baselines is modest (1–6 % overall) and comes from forecasts more
  than 5 laps ahead. Over the next 1–5 laps no model beats "no change" by much: the
  lap-to-lap spread (MAE about 0.6 s) is far larger than a few laps of wear.
* Intervals are reliable up to 30 laps ahead: 80 % and 95 % coverage within about
  2 points of nominal in cross-validation and the forward test.
* **Beyond 30 laps ahead the model is biased and its intervals too narrow** in
  cross-validation: laps run 1.2 s faster than forecast on average, and 95 %
  intervals cover 76 %. In 2025 coverage was 92 %, with less bias. Very long
  stints are run by drivers managing their tyres, a choice the model cannot see from
  the first 3 laps (selection effect). Treat forecasts beyond 30 laps with caution.
* On circuits the model has not seen it is still better than both baselines (0.832
  vs 0.858–0.869), but 95 % coverage beyond 30 laps falls to 85 %.

## Limitations

* **Compounds are roles, not Pirelli compounds.** "Soft" is C3 at one event and C5 at
  another; OpenF1 does not say which, and `ref.compound_allocation` is empty. Circuit
  terms absorb part of this; per-event nominations would be a clear improvement.
* **Fuel and track evolution are one term.** They cannot be separated from race laps.
* **Tyre management and stint plans are not modelled** (see the long-horizon bias).
  Updating a stint's wear from its own laps as they arrive is a natural extension
  (M02/M13).
* **No abrupt drop-off ("cliff") term.** The concave curve does not anticipate a
  cliff; remaining tyre life is left to pit-window work (M13), which needs pit loss
  (M10).
* **Dry tyres only.** Wet races are left out; intermediates and wets have no model.
* **Conditions are held at the forecast origin.** Track temperature and traffic
  later in the stint are not forecast.
* **Intervals are marginal** over laps, not per stint: errors within a stint are
  correlated, so a stint's whole path can fall outside its band.
* **Seasons 2023–2025 only.** 2026 is a new regulation era (new cars and tyres): do
  not apply this model to 2026 races without validating it there.
* **The trees' file was hashed after the fact.** Since 2026-12-18 the registry also checks
  `booster.joblib` (`companion_sha256`). For v5, registered before that, the hash was recorded
  from the file as it was then; no earlier copy existed to compare it with. The same holds for
  pace v1–v4.
* Parameter uncertainty (epistemic) is not reported separately; the intervals are
  predictive.

## Reproducing

```powershell
.\.venv\Scripts\apex features build --seasons 2023-2025
.\.venv\Scripts\apex models tyre train
.\.venv\Scripts\apex report models
```

`apex models tyre train` compares all specifications and registers the one the rule
chooses. To rebuild the linear version 4, pass `TyreConfig(candidates=(<the v3 specification>,))` to
`train_tyre_model`; the registry row holds this configuration.

The same configuration, feature files and code version are registered once. The v5
row records commit `0ba16b1`, whose code and feature set v4 it was built from; a version built
from uncommitted code carries the `-dirty` suffix.
