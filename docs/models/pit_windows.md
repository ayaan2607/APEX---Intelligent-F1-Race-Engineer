# Model card: dynamic pit windows and rival response (Milestone 13, M04)

`apex.strategy` evaluates, at the end of any lap, when a car could undercut or
overcut the cars just ahead of it. The numbers below come from
`apex strategy backtest`, which scores real undercut attempts of 2025 with every
model fitted on 2023–2024 only. Decisions W1–W8 in the architecture record the
design. The rival-response model is registered as `response` v2
(`apex models response train`).

**In short:** when the stops that really followed are known, the race simulator
predicts undercuts better than the historical rate and about as well as a simple
logistic on the gap. When the rival's response and everyone's plans must be
assumed, as they must live, the raw probabilities are overconfident and lose to the
historical rate on log loss. A correction fitted on 2023–2024 (`window_calibration`
v5) fixes that: the corrected probabilities beat the historical rate and are about
as well calibrated as 137 cases can show. They are still slightly worse than the
logistic on the gap alone. The simulator's value is in comparing stop laps, not in
improving the odds of an immediate undercut. Overcut probabilities are uncorrected.

> **Run again in Milestone 14** after fixing how stops are read (cars in the pit lane at
> the snapshot, drives through the pit lane, missing 2023 records). The design did not
> change. Two 2025 targets that were missed are now met: the corrected Brier is within
> 0.005 of the gap logistic (it was 0.0059 worse), and the raw confident predictions are
> within 10 points. `window_calibration` v2 replaces v1.

> **Tried in Milestone 15 and not adopted:** next stops from the rival stop forecast instead
> of the circuit's usual plan. Better on 2023–2024, not on 2025 (corrected Brier 0.209). The
> current method was scored again with the corrected 2023 stop data: corrected Brier 0.201,
> ECE 0.074, every target as below. `window_calibration` v4 is this method's correction,
> fitted again; its coefficients equal v2's within 0.002. Do not use v3.

> **Run again on 2026-12-17** after correcting the tyres of nine races (decision X9), with the
> same design. `response` v2 and `window_calibration` v5 replace v1 and v4. The tables below
> are from this run. Run with the same code on the old data, the backtest gives the earlier
> results again. The changes on 2025 are small. The corrected probabilities, which are the ones
> used, still meet every target. The raw ones now miss one more: where they say 0.5 or above
> they are 10.04 points too high, and the limit is 10 (before: 9.2).
>
> | Brier / log loss, 137 attempts of 2025 | Before | After |
> |---|---|---|
> | Stops known | 0.1941 / 0.577 | 0.1932 / 0.576 |
> | Predicted, raw | 0.2431 / 0.745 | 0.2398 / 0.736 |
> | Predicted, corrected | 0.2015 / 0.591 | 0.2016 / 0.591 |

## How a window is computed

1. **Race state** (W1): order, gaps, tyres, stops and track status at the end of a
   lap, from the as-of feature store. Lapped cars' times are estimates and flagged.
2. **Pace** (W2): a car's current pace is the median of its last clean laps after
   removing tyres, fuel, track and traffic with M01's tyre curve. The window
   (3–20 laps) is chosen by the error over the next 10 laps; 20 won on 2023–2024
   (MAE 0.420 s against 0.450 s for 3 laps). Estimates from few laps are shrunk
   towards the field; below 3 clean laps the field median is used.
3. **Simulation:** the Milestone 12 engine plays the next laps forward from that
   state, 500 times, with the same random draws for every candidate lap.
4. **Undercut:** the focus car stops on each of the next 8 laps before the rival's
   planned stop. The rival covers (stops the next lap) or stays on its plan; the
   response model weights the two.
   **Overcut:** the rival stops first, on its planned lap, and the focus car stays
   out and stops on each later lap.
5. **Correction** (W8, undercuts only): `sigmoid(1.68 + 0.25·logit(p) − 0.71·gap)`.
   The raw value is stored next to it as `p_gain_raw`. For one rival at one moment
   the gap is fixed, so the correction never changes which lap is strongest, but it
   does change how many laps reach 0.5.
6. **Window:** the laps where P(ending ahead) ≥ 0.5: earliest, strongest, latest.
   Each lap also has the expected time gain against the rival, the chance of
   rejoining within 1.5 s behind a slower car, and the probability lost to a cover.

Assumed plans: the circuit's usual plan. A car past its usual stop lap is assumed
to stop 5 laps later, the median for such cars in 2023–2024, however late they were.

## Rival response (`response` v2)

P(the car ahead pits on the next lap after being undercut), from the gap, both tyre
ages, the race left, and the rival's compound and stops. 547 green attempts in
2023–2024, race-grouped 5-fold cross-validation; 290 in 2025 as a forward test.

| | Log loss CV | Brier CV | ECE CV | Log loss 2025 | Brier 2025 | ECE 2025 |
|---|---|---|---|---|---|---|
| Historical rate | 0.475 | 0.149 | 0.068 | 0.423 | 0.127 | 0.082 |
| **Logistic, v2** | **0.412** | **0.132** | **0.031** | **0.375** | **0.120** | **0.068** |
| Logistic, v1 | 0.405 | 0.128 | 0.031 | 0.385 | 0.124 | 0.079 |

With the corrected tyre ages version 2 is slightly worse in cross-validation and slightly
better on 2025. With 98 and 43 covers neither difference says much.

Rivals covered less often in 2025 (14.8 %) than in 2023–2024 (17.9 %), which is most
of the 2025 calibration error.

## Backtest on 2025

137 green attempts with a known outcome (the rival stopped within 15 laps); 49.6 %
succeeded. Each prediction uses only the state at the end of the lap before the
stop. *Noise floor*: the ECE a perfectly calibrated model would show by chance at
this sample size.

| Predictor | Log loss | Brier | ECE (noise floor) | P ≥ 0.5: n, predicted, real | Gap-change MAE |
|---|---|---|---|---|---|
| Simulator, stops known | **0.576** | **0.193** | 0.104 (0.083) | 83, 0.759, 0.675 | 4.8 s |
| Simulator, response and plans predicted, raw | 0.736 | 0.240 | 0.128 (0.089) | 87, 0.710, 0.609 | 6.9 s |
| **The same, corrected** | 0.591 | 0.202 | 0.077 (0.091) | 80, 0.724, 0.650 | – |
| Logistic on the gap alone | 0.581 | 0.198 | 0.083 (0.099) | 77, 0.676, 0.688 | – |
| Historical rate | 0.693 | 0.250 | 0.099 (0.108) | 0 | – |

| Target | Stops known | Predicted, raw | Predicted, corrected |
|---|---|---|---|
| Beat the historical rate on Brier and log loss | **Met** | **Missed** (log loss) | **Met** |
| Brier within 0.005 of the gap logistic | **Met** (better) | **Missed** (0.042 worse) | **Met** (0.0037 worse) |
| ECE ≤ 0.05 (corrected: ≤ noise floor + 0.02) | **Missed** (0.104; noise floor 0.083) | **Missed** (0.128) | **Met** (0.077, limit 0.111) |
| Where P ≥ 0.5, real rate within 10 points | **Met** (8.4) | **Missed** (10.1) | **Met** (7.4) |
| One evaluation (8 laps × 2 responses × 500) under 2 s | **Met** (0.47 s, measured in Milestone 14) | – | – |

The corrected column's ECE target was set relative to the noise floor before the run:
at this sample size a perfect model would itself miss 0.05.

## Correction (`window_calibration` v5)

Fitted on 323 undercuts of 2023–2024, each scored by a simulator whose models were
fitted on the other season. Held-out results (fitted on one season, scored on the
other, pooled):

| | Log loss | Brier | ECE (noise floor) |
|---|---|---|---|
| Raw | 0.776 | 0.235 | 0.136 (0.052) |
| **Corrected** | **0.575** | **0.196** | **0.066** (0.060) |
| Logistic on the gap alone | 0.581 | 0.198 | 0.094 (0.063) |
| Historical rate | 0.695 | 0.251 | 0.094 (0.069) |

The small advantage over the gap alone in 2023–2024 did not carry over to 2025.

**Why the raw predicted setting is worse.** With the real response but assumed plans,
Brier is 0.207, so the response model accounts for about two thirds of the gap to
0.193 and the assumed plans for the rest. Part of the first is how the test is
built: scoring needs a rival that stops within 15 laps, and such rivals cover more
often (about a third) than all rivals (about a sixth), whom the model learns from.
It therefore expects too few covers here, which makes the undercut look too good.

## How honest is the 2025 test

An early version was scored on 2025 before the design was final; its predicted
setting already failed then (Brier 0.274). The changes since were chosen and
measured on 2023–2024 data, not tuned on 2025 scores. The rule for overdue cars was
prompted by looking at the windows of one 2025 race. So 2025 is not a fully clean
test:

1. A bug in the race engine: a car in the pit lane held up the cars behind it. This
   was the largest fix (2024 known-stops Brier 0.236 → 0.186) and also changed
   Milestone 12 (see `simulation.md`).
2. Stops draw from the spread of pit-lane times within a race (80 %: −0.7 to
   +2.7 s), not from the interval of a circuit's average loss.
3. Pace spread counts only the part of the error specific to a car (0.32 s a lap);
   the part shared by the field (0.21 s) does not change the order.
4. Pace estimates from few laps are shrunk; overdue cars stop 5 laps later.

Averaging the rival's stay-out over real stay-out lengths was tried on 2024 and
rejected (Brier 0.235 against 0.214). The Milestone 13 design was run once on 2025, then
once more with two reporting corrections and identical predictions.

The correction was designed after those 2025 results showed the overconfidence. Its
form and coefficients come from 2023–2024 only, and it was scored on 2025 once, with
no change afterwards. The Milestone 14 rerun changed the input data, not the method.

## Limitations

* Green-flag, dry running only; safety-car stops belong to M05.
* One rival at a time, ahead of the focus car and within 5 s. Overcuts are not
  backtested: no comparable set of labelled overcut attempts was built.
* Calibration can only be checked on stops that happened. Teams stop when they
  expect to gain, so attempts are not a random sample of possible stops.
* Every attempt behind the correction stopped on the first candidate lap. Applying
  it to later laps is an extrapolation that has not been tested.
* Plans are the circuit's usual plan, not each team's. `p_cover`, `p_stay`,
  `response_risk` and all overcut values are raw simulated numbers.
* Registered pit-loss, safety-car and overtaking models used by
  `apex strategy windows` may have been trained on seasons that include the race;
  the stored assumptions say so. The backtest refits them.

## Reproducing

```powershell
.\.venv\Scripts\apex models response train
.\.venv\Scripts\apex strategy calibrate
.\.venv\Scripts\apex strategy windows --event 2025-05 --driver norris --laps 15-28
.\.venv\Scripts\apex strategy backtest --output data\reports\strategy_backtest_2025.json
```

Seed 7; the same seed and data reproduce every number above.
