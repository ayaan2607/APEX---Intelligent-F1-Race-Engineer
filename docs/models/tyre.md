# Model card: tyre model (M01), version 3

Registered as `ml.model_version` `tyre` v3 (2026-12-15), trained on feature set `lap`
v3. Every number below comes from `data/models/tyre/v3/evaluation.json`, produced by
`apex models tyre train`, unless it says otherwise. Version 2 learned from some pit
in-laps (see [below](#version-3-against-version-2)). Version 1 was trained on feature set v1, whose track status
let laps behind the safety car at rolling starts pass as clean (decision T6); do not
use it.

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

Dry races 2023–2025 (OpenF1 timing, feature set `lap` v3): 63 races at 24 circuits,
61,103 clean laps in 3,068 stints. Left out: 7,824 laps of wet races (at least 5 % of
laps on intermediates or wets) and 6,838 laps that were not clean (not run entirely
under green, pit in- and out-laps, compound changes). Sprints are not used.

## Model

Lap time = constant per driver and race + fuel_track·lap + compound offset + wear by
compound (linear plus squared tyre age) + warm-up (stint laps 1–3, race laps 2–3) +
track temperature + traffic (car ahead within 1, 1–2, 2–3 s). Circuit-specific trend,
offsets and wear are shrunk to the season-wide terms (ridge, λ = 1e5); laps are
Huber-weighted (δ = 1 s) so slow laps from mistakes and damage count less. Estimated
within each driver's race: pit stops reset tyre age while laps keep counting, which
separates wear from the fuel-and-track trend.

Selected terms (season-wide):

| Term | Estimate |
|---|---|
| Fuel and track evolution | −0.053 s per lap |
| Traffic: car ahead < 1 s / 1–2 s / 2–3 s | +0.44 / +0.20 / +0.09 s |
| Track temperature (within a race) | +0.041 s per °C |
| Race lap 2 / lap 3 | +0.78 / +0.17 s |
| First flying lap of a stint | −0.07 s |

Tyre age alone (`tyre_delta`, season-wide terms, 35 °C), seconds slower than new:

| Compound | 10 laps | 20 laps | 30 laps |
|---|---|---|---|
| Soft | 0.87 | 1.57 | 2.13 |
| Medium | 0.67 | 1.20 | 1.59 |
| Hard | 0.54 | 0.98 | 1.33 |

Wear is concave: fastest over the first laps of a set, flattening later. The strong
shrinkage chosen by validation leaves circuit curves close to the season-wide ones
(Bahrain hard at 30 laps: 1.81 s; Monaco hard: 1.14 s).

## Validation

The forecast task: after a stint's first 3 clean laps, predict each later clean lap's
time (the forecast starts from the median of anchor time minus model value).
Conditions are held at the last anchor lap's values. Scored on clean laps only.

Protocol, fixed before results were seen (decision T3):

1. Selection: race-grouped 5-fold cross-validation on 2023–2024, intervals calibrated
   by inner race-grouped folds. Ten specifications were compared; the lowest MAE
   wins, and boosted trees had to beat the best linear model by 1 %.
2. Forward test: fitted on 2023–2024, scored once on 2025.
3. Unseen circuits: leave-one-circuit-out over 2023–2025.

Overall MAE (seconds; lower is better):

| | Flat (B0) | Global linear (B1) | **Tyre v3** |
|---|---|---|---|
| Cross-validation 2023–2024 | 0.876 | 0.877 | **0.836** |
| Forward test 2025 | 0.856 | 0.832 | **0.800** |
| Unseen circuits | 0.869 | 0.857 | **0.833** |

Boosted trees on the linear model's residuals reached 0.828 in cross-validation: 0.9 %
better, just under the 1 % margin, so the simpler model was kept. (It was 0.4 % in
version 2.)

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

| Horizon | Laps | MAE B0 | MAE B1 | MAE v3 | Bias v3 | 80 % coverage | 95 % coverage | 95 % width |
|---|---|---|---|---|---|---|---|---|
| 1–5 | 4,686 | 0.622 | 0.617 | 0.600 | −0.04 | 0.81 | 0.94 | 3.4 s |
| 6–10 | 4,140 | 0.729 | 0.730 | 0.688 | −0.16 | 0.82 | 0.95 | 4.1 s |
| 11–20 | 6,062 | 0.912 | 0.905 | 0.831 | −0.25 | 0.81 | 0.95 | 4.6 s |
| 21–30 | 2,580 | 1.143 | 1.051 | 1.068 | −0.46 | 0.84 | 0.94 | 5.6 s |
| 31+ | 1,012 | 1.400 | 1.255 | 1.305 | −0.13 | 0.79 | 0.94 | 7.9 s |
| all | 18,480 | 0.856 | 0.832 | 0.800 | −0.20 | 0.82 | 0.95 | 4.5 s |

Bias is actual − predicted: negative means laps were faster than forecast.

## What the results mean

* The gain over the baselines is modest (4–7 % overall) and comes from forecasts more
  than 5 laps ahead. Over the next 1–5 laps no model beats "no change" by much: the
  lap-to-lap spread (MAE about 0.6 s) is far larger than a few laps of wear.
* Intervals are reliable up to 30 laps ahead: 80 % and 95 % coverage within about
  2 points of nominal in cross-validation and the forward test.
* **Beyond 30 laps ahead the model is biased and its intervals too narrow** in
  cross-validation: laps run 1.2 s faster than forecast on average, and 95 %
  intervals cover 79 %. In 2025 coverage held (94 %), with less bias. Very long
  stints are run by drivers managing their tyres, a choice the model cannot see from
  the first 3 laps (selection effect). Treat forecasts beyond 30 laps with caution.
* On circuits the model has not seen it is still better than both baselines (0.833
  vs 0.857–0.869), but 95 % coverage beyond 30 laps falls to 85 %.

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
* Parameter uncertainty (epistemic) is not reported separately; the intervals are
  predictive.

## Reproducing

```powershell
.\.venv\Scripts\apex features build --seasons 2023-2025
.\.venv\Scripts\apex models tyre train
.\.venv\Scripts\apex report models
```

The same configuration, feature files and code version are registered once. The v3
row records the code version it was built with; a version built from uncommitted
code carries the `-dirty` suffix.
