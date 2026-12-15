# Exploratory analysis, Milestone 7 (2026-12-15)

Source: feature set `lap` v1 (v2, Milestone 8, corrects track status for starts and
restarts behind the safety car: 336 of 82,142 rows in 6 sessions change, so these
results are not materially affected) for every race and sprint of 2023, 2024 and 2025
(OpenF1 timing), built with `apex features build --seasons 2023-2025`. Notebooks:
`notebooks/01_data_coverage.ipynb`, `02_lap_time_decomposition.ipynb`,
`03_context_and_baselines.ipynb`. All numbers below come from running them; their
outputs are not committed. These are descriptions to guide Milestones 8–10, not
model results.

## 1. Coverage

| Season | Races | Sprints | Rows (laps n ≥ 2) | Clean laps (races) |
|---|---|---|---|---|
| 2023 | 22 | 6 | 25,998 | 21,353 of 23,945 (89 %) |
| 2024 | 24 | 6 | 28,389 | 23,572 of 26,093 (90 %) |
| 2025 | 24 | 6 | 27,755 | 22,676 of 25,727 (88 %) |

82,142 rows in total; 1,713 laps had no row because the driver never completed
another lap (finish, retirement, or a lap that could not be placed in time).

* Unknown features are rare and explained: no green stint lap yet for the
  recent-pace median (8.3 % of rows, mostly the first laps after a pit stop or a
  neutralisation), no car ahead (5.4 %, leaders), no previous crossing (2.1 %), lap
  time missing in the source (37 rows), one stint start missing because its source
  record was invalid (2025 Australia, Lawson).
* Targets: lap time missing once; sector 1 missing on 0.4 % of laps.
* `cutoff_utc − features_as_of_utc` is 0 for every row: the newest input of each
  row is the driver's own line crossing, never anything later (as designed).
  Weather is on average 30 s old at the cutoff (max 133 s).
* Compounds on clean race laps: hard and medium dominate; soft is 7–15 %; wet-weather
  tyres 3–8 %.

## 2. Lap-time decomposition (dry races, clean laps)

Within-race least squares, `lap_time = a[driver, race] + fuel·lap +
Σ deg_c·tyre_age·[compound c]`, 95 % intervals from resampling whole races:

| Season | Fuel and track (s/lap) | Soft (s/lap of age) | Medium | Hard |
|---|---|---|---|---|
| 2023 | −0.053 (−0.060, −0.045) | 0.043 (0.024, 0.056) | 0.046 (0.033, 0.063) | 0.036 (0.023, 0.053) |
| 2024 | −0.052 (−0.060, −0.045) | 0.047 (0.023, 0.074) | 0.031 (0.013, 0.058) | 0.034 (0.020, 0.054) |
| 2025 | −0.048 (−0.054, −0.042) | 0.041 (0.030, 0.051) | 0.040 (0.028, 0.048) | 0.030 (0.024, 0.038) |

* **Fuel and tyre wear can be separated only across stints.** Within a stint both
  grow by one per lap; the fit is identified because a pit stop resets tyre age
  while the lap count keeps running. The "fuel" term also contains track
  evolution: the two are not separable from race laps alone (M01 must not call it
  fuel).
* Lap time falls about 0.05 s per lap from fuel burn and track evolution, stable
  across seasons. With a 57-lap race that is about 3 s from start to finish, of the
  same order as tyre wear over a long stint: **raw lap-time slopes are not
  degradation** (CLAUDE.md M01).
* Average linear wear is 0.03–0.05 s per lap of tyre age, with wide intervals and
  overlapping compounds. A season-wide compound effect is weak; the **circuit
  dominates**: per-race estimates in 2024 range from about 0.01 (Baku medium) to
  0.14 s/lap (Shanghai medium), and Qatar fits slightly negative (a tyre-life limit
  that race forced short stints). M01 needs circuit-level effects with shrinkage.
* The fit removes about 30 % of within-race spread (sd 1.0 → 0.7 s, residual MAE
  about 0.5 s): most lap-to-lap variation is not fuel or linear wear.
* The mean residual by tyre age (notebook 02, figure) is not linear at high ages;
  M01 should test non-linear wear and a cliff term.
* Single-race estimates with one short stint per compound are meaningless (2024
  Monza soft fitted −0.49 s/lap before the 100-lap minimum was applied).

## 3. Context effects (races, lap time relative to the stint's clean median)

| Lap kind | Laps | Median (s) | 90th percentile (s) |
|---|---|---|---|
| Green | 67,768 | 0.0 | +1.0 |
| Pit in | 2,241 | +4.3 | +27.9 |
| Pit out | 2,386 | +20.5 | +53.8 |
| VSC | 817 | +19.2 | +33.1 |
| Safety car | 2,467 | +41.4 | +60.0 |
| Red flag | 40 | stoppage length | |

* Neutralised and pit laps are a different population and must be filtered or
  modelled separately; `clean_lap_filter()` removes them.
* **Traffic:** with less than 1 s to the car ahead (at the line), clean laps are on
  average 0.46 s slower than the stint median, against 0.07 s with more than 3 s
  (medians 0.13 vs −0.05). The effect fades from 1 to 3 s. Dirty air must be a pace
  feature, not degradation.
* **Track temperature:** no monotonic within-stint effect in these bins (circuits
  differ in temperature, and most of the variation is between races). A
  temperature effect has to be estimated within races or with circuit effects.
* **Rain:** raining at the cutoff on 1–6 % of race laps; wet-weather tyres on 3–8 %.
  Too few to model with dry laps; handle as a separate regime.
* **Tails:** clean laps relative to the stint median: 1 % below −2.2 s, 5 % above
  +1.6 s, 1 % above +5.3 s (mistakes, lifts, damage, blue flags). Use robust losses
  or anomaly handling (M02); do not trim silently.

## 4. Naive as-of baselines (clean race laps)

| Season | Laps | MAE last lap (s) | MAE median of last 3 green laps (s) | Bias of that median (s) |
|---|---|---|---|---|
| 2023 | 20,235 | 0.85 | 0.82 | −0.32 |
| 2024 | 22,451 | 0.70 | 0.62 | −0.09 |
| 2025 | 21,602 | 0.68 | 0.58 | −0.14 |

These are the floors for M02: a pace model has to beat about 0.6–0.8 s MAE on clean
laps. The negative bias (the next lap is faster than the recent median) is the fuel
and track trend of section 2 (about 2 laps of lag, ~0.1 s) plus, in 2023, more
recovery after neutralisations; worth checking in M02.

## 5. Data issues found

* A first version of the recent-pace feature averaged safety-car and red-flag laps
  (after the 2024 Japanese GP restart it reported 1,650 s); it now uses green laps
  only, judged from race-control messages known at the cutoff.
* Around red flags OpenF1 can date a lap's start before the previous lap's end
  (2024 Japan, lap 2); lap labels use each lap's own window.
* 2025 Azerbaijan qualifying has stints and pit stops but no laps in OpenF1; 2025
  Australia has an invalid stint record (Lawson, stint 3). Both are reported, not
  repaired.
* 2023 Imola was cancelled; its five OpenF1 sessions are reported as unmatched.

## 6. Implications for Milestones 8–10

1. M01 target: degradation net of a fuel-and-track trend, estimated across stints,
   with circuit effects (shrunk), non-linear wear and uncertainty. Train on clean
   laps; validate by race (and season) groups.
2. M02: include gap to the car ahead and recent green pace; robust loss; report
   against the section 4 baselines.
3. Auxiliary models (M10): pit-lane loss from pit in/out laps; SC/VSC laps are
   +41 s / +19 s on median and need their own handling in simulation.
4. Keep wet sessions as a separate regime until there is enough data.
