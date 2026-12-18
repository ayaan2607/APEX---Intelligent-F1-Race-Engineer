# Model card: practice intelligence (M03), version 3

> **2026 season (Milestone 21):** `practice` v4 (2026-12-18) keeps the race-pace prior of v3 and has a wear prior fitted on 2023–2026, each 2026 race counted 3 times: 0.0261 against 0.0266 s/lap on races 12–23 of 2026, 80 % ranges 81.7 % against 66.7 %. Adapting the pace prior made it worse (0.345 against 0.335 s), so it was not changed. See [`season-check.md`](season-check.md).

Registered on 2026-12-17 as `practice` v3. Numbers below come from its
`data/models/practice/v3/evaluation.json` and, for the priors compared with it, from
`apex models practice evaluate` on the same data; decisions M1–M5 in the
architecture record the design. Version 1, registered earlier the same day, found
long runs with a band around each set's fastest lap. That missed race simulations
that follow a push lap on the same set, so v2 replaced it. Version 3 has the same design and inputs; only the race
laps of nine races changed, whose tyres OpenF1 dates one lap early (decision X9). The
registered priors' errors moved by at most 0.001 s in race pace and 0.0005 s/lap in wear.

**In short:** the wear prior uses practice and beats circuit history. The race-pace
prior is qualifying gap plus season form: FP2 long-run pace did not improve it in
cross-validation, so the registered prior does not use it.

| Prior | Predicts | Registered | Main result |
|---|---|---|---|
| Race pace | Each driver's race pace relative to the field median (% of a lap) | Qualifying gap + season form | 2025: MAE 0.265 s against 0.305 s for form alone; FP2 long runs did not help (CV 0.259 s for both) |
| Tyre wear | Race wear per compound at the circuit (s/lap of tyre age) | Circuit history moved by practice long runs | 2025: MAE 0.0178 against 0.0205 s/lap for circuit history |

## Data

Practice, qualifying and race laps of 2023–2025 (OpenF1), with their stints and
teams. Wet sessions are left out: 31 sessions where at least 5 % of laps were on
wet tyres, or races where at least 3 drivers used them. That leaves 62 races and
1,173 driver-races. Sprint weekends have only FP1, and sprint sessions are not used.

**Targets** come from one robust fit per race on clean laps (no lap 1, out-laps,
in-laps or laps over 107 % of the driver's median): a level per driver, an offset
per compound, a fuel-and-track trend per lap and a wear rate per compound. A
driver's relative race pace is their level minus the field median, as a percentage
of the race's median lap: 0.1 % is about 0.09 s a lap. Wear targets use compounds
run for at least 100 laps in the race. Fits with fewer laps were unreliable, mostly
on softs.

**Inputs**, all from sessions that start before the race:

* **Season form:** exponentially weighted mean of the driver's earlier race paces
  (half-life 4 races). A driver new to the season takes the team-mate's form.
* **Qualifying gap:** best qualifying lap against the field median. A gap of more
  than 3 % (no representative lap) counts as unknown.
* **FP2 long runs:** one set, cool-down laps dropped, at least 5 laps within ±2 % of
  the set's median. Each run is corrected for compound and tyre age and compared with
  the session's median run, then shrunk toward the field by `laps / (laps + 10)`.
  1,600 long runs were found: 714 in FP1, 713 in FP2 and 173 in FP3. A median of 17
  drivers per weekend had an FP2 long run.
* **Practice wear:** lap-weighted slope of the weekend's long runs (all practice
  sessions), minus the race fuel trend.

## Race-pace prior

Three kinds were compared:
- **form:** season form only (baseline B0);
- **quali:** form plus qualifying gap (baseline B1);
- **full:** B1 plus FP2 long-run pace (the candidate).

The kind was chosen by event-grouped cross-validation MAE on 2023–2024. MAE is in
seconds per lap; "rank" is the Spearman correlation of predicted and actual order
within each race, averaged over races.

| | form (B0) | **quali (B1, registered)** | full (+ FP2 long runs) |
|---|---|---|---|
| CV 2023–2024 (775 driver-races): MAE / rank | 0.287 / 0.83 | **0.259 / 0.87** | 0.259 / 0.87 |
| Forward 2025 (398) | 0.305 / 0.73 | **0.265 / 0.80** | 0.263 / 0.80 |
| Leave-one-circuit-out (1,173) | 0.294 / 0.80 | **0.260 / 0.85** | 0.259 / 0.85 |

The registered prior is `0.66 × form + 0.34 × qualifying gap` (both in % of a lap).
A missing input adds a small constant.

**Why practice pace did not help:**
- Long-run pace on its own does relate to race pace: the Spearman correlation is
  0.60 for FP2 runs, 0.32 for FP1 and 0.20 for FP3.
- Most of that is already in qualifying and form. Against what those leave
  unexplained, the correlation is 0.15 for FP2, 0.06 for FP1 and −0.01 for FP3.
- Unknown fuel loads and engine modes make one team's run hard to compare with
  another's.
- The differences between `quali` and `full` (±0.003 s) are well within noise.
  About 400–800 driver-races give a standard error of roughly 0.01 s.

**Caveat:** the FP2-only choice and the smaller term set of `full` were made with
2025 results visible, so its 2025 figure is optimistic. The registered prior uses
neither.

**Intervals:** residual quantiles from inner event-grouped folds.

| Coverage 80 % / 95 % | all | with an FP2 long run | without |
|---|---|---|---|
| CV 2023–2024 | 0.80 / 0.95 | 0.80 / 0.95 | 0.81 / 0.95 |
| Leave-one-circuit-out | 0.81 / 0.95 | 0.80 / 0.94 | 0.82 / 0.96 |
| Forward 2025 | 0.76 / **0.90** | 0.76 / 0.89 | 0.77 / 0.91 |

The 2025 95 % interval is about 5 points short: drivers' race pace was less
predictable from form in 2025, and B0's coverage drops in the same way. This misses
the ±3-point target; treat the 95 % bound as narrower than its label.

## Wear prior

- **circuit** (baseline): the circuit's earlier races, shrunk to the compound median
  with 2 pseudo-races.
- **blend** (registered): the baseline plus 0.19 times the event's practice wear
  deviation. The deviation is practice wear minus the compound's typical practice
  value, clipped to ±0.15 s/lap. Practice slopes are biased (lighter, varied fuel)
  and about five times as spread as race wear, so only the deviation is used. The
  weight is fitted against leave-one-race-out baselines.

Results below are wear MAE in s/lap, and race stint forecasts: lap times after a
stint's first three laps, forecast with the predicted wear.

| | circuit (baseline) | **blend (registered)** |
|---|---|---|
| Leave-one-season-out, mean of 3 seasons: wear MAE / stint MAE | 0.0255 / 0.812 s | **0.0235 / 0.796 s** |
| 2023 (41 race-compounds) | 0.0284 / 0.771 s | 0.0279 / 0.778 s |
| 2024 (44) | 0.0277 / 0.843 s | **0.0249 / 0.794 s** |
| 2025 (45) | 0.0205 / 0.823 s | **0.0178 / 0.816 s** |
| 2025 by compound (soft 7, medium 21, hard 17), v2 for the baseline | 0.022 / 0.021 / 0.018 | **0.016 / 0.018 / 0.018** |

The blend wins on wear in every season. It improves stint forecasts in 2024 and
2025 but is slightly worse in 2023 (+0.007 s). Hard-compound priors barely move,
because hard long runs in practice are rare. The 80 % interval is about −0.031 to
+0.037 s/lap around the estimate.

Compound offsets (soft and hard against the medium) come from circuit history only:
practice cannot separate fuel loads between runs on different compounds.

## Using it

```powershell
.\.venv\Scripts\apex practice priors --event 2025-05
```

This prints each driver's prior with its 80 % interval and the inputs it came from,
and each compound's wear and offset with the practice evidence. Wet sessions of the
weekend are listed and left out. The simulator calls
`PracticeModel.weekend_priors(...)` (`PracticePriorPredictor`) and gets
`WeekendPriors`.

## Limitations

* **Practice adds little to race-pace priors.** Qualifying and form carry almost all
  of what can be predicted before the race. FP2 long runs remain available as an
  input and are reported, but are not used.
* **Sprint weekends** have one practice session and no FP2. Sprint results are not
  yet an input, though they are an obvious one for a later version.
* **Wet weekends:** wet sessions are dropped. A weekend with a wet qualifying session
  falls back to form for every driver. Wet races are neither targets nor form.
* **Race pace is measured on clean laps** relative to the field. Traffic, damage
  and strategy (for example, a driver managing tyres) are in the target, not
  explained by the prior.
* **Soft-compound wear** rests on few races with enough soft laps (15 across 2023–2025).
* **The 2025 95 % pace interval under-covers** (0.90).

## Reproducing

```powershell
.\.venv\Scripts\apex models practice train
.\.venv\Scripts\apex report models
```

v1 and v2 carry a `-dirty` code version: they were trained from uncommitted code
before the Milestone 11 commit.
