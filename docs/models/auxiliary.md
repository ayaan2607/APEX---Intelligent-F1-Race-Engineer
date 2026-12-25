# Model card: auxiliary models for the simulator, version 1

Four models registered by `apex models aux train`: `pit_loss` v1, `safety_car` v1 and
`weather` v1 on 2026-12-15, and `overtake` v2 on 2026-12-17. Every number below comes from
`data/models/<name>/v<N>/evaluation.json`. Decisions A1–A5 in the architecture record
the design.

| Model | Predicts | Data | Main result |
|---|---|---|---|
| `pit_loss` | Race time lost by one stop, per circuit, green or neutralised | 4,399 stops, 2018–2025 | 2025 MAE 3.49 s vs 4.09 s (global median) |
| `safety_car` | Per-lap chance of an SC or VSC | 70 races, 74 deployments, 2023–2025 | Log loss 0.0868 vs 0.0926 (constant rate) |
| `overtake` | Chance a car within 3 s passes the car ahead this lap | 32,942 pairs, dry races 2023–2025 | 2025 log loss 0.127 vs 0.206; ROC AUC 0.91 |
| `weather` | Track temperature and rain 5–30 min ahead | 70 races, about 10,700 station readings per horizon | Rain log loss about half of climatology; temperature only slightly better than persistence |

## 1. Pit loss

**Measured loss** of a stop on in-lap `L`: in-lap plus out-lap, minus the field's
median for the same two laps (cars that did not pit on either), minus twice the
car's own pace offset on nearby green laps. Comparing with the field on the same
laps means a stop under a safety car is measured against the field's slow laps.

Stops left out (counted): 217 on lap 1, 283 with a pit-lane time above 50 s (red-flag
stops, problems), 21 without both lap times, 802 without enough reference laps (stops
at the end of a race or with fewer than 5 cars to compare). Of the 4,399 measured
stops, 674 were neutralised: lap `L` or `L+1` was run slowly by the whole field.

**Model:** each race's median green loss. Per circuit, a weighted median of its
races, blended with the global value (one race of weight). A neutralised stop costs
0.73 × the green loss. Intervals are residual quantiles from leave-one-season-out
fits, separately for green and neutralised stops. The recency weight was chosen by
leave-one-season-out MAE on 2018–2024: 5.18 s with equal weights (1.0), against 5.30
and 5.45 s for 0.7 and 0.5. Pit lanes changed rarely enough that older seasons help
more than they mislead.

Estimates range from 19.7 s (Spa) to 28.1 s (Singapore); the global green loss is
22.8 s.

| | Global median (baseline) | **Circuit model** |
|---|---|---|
| 2025 forward, green stops (482): MAE / median error | 3.08 / 1.66 s | **2.70 / 1.30 s** |
| 2025 forward, neutralised (66): MAE | 11.5 s | **9.2 s** |
| Leave-one-season-out, green (3,725): MAE / median error | 3.67 / 2.10 s | **3.08 / 1.50 s** |
| Leave-one-season-out, neutralised (674): MAE | 16.9 s | **15.3 s** |
| Coverage 80 % / 95 %, leave-one-season-out | 0.80 / 0.95 | **0.81 / 0.95** |
| Coverage 80 % / 95 %, 2025 green stops | 0.81 / 0.95 | 0.80 / 0.93 |

Errors are skewed: a slow stop (a wheel problem) costs seconds more, while no stop is
much faster than the circuit's norm. Hence the asymmetric green interval: −2.4 to
+5.7 s around the estimate at 80 %.

**Limitations**

* **Neutralised stops are barely predictable** (median error 6.5 s). What a stop
  under a safety car saves depends on when in the neutralisation it is made and how
  bunched the field is; the simulator should treat this loss as a wide distribution
  (80 % interval about ±17 s), not a number.
* **Pit-lane changes:** Singapore and Zandvoort raised their pit-lane speed limit in
  2025 and their losses fell by 4–6 s; a model of past seasons cannot know that. A
  known change should be entered by hand.
* **Wet races** are not separated (no compound data before 2023); the per-race median
  keeps one wet race from moving a circuit's estimate.
* Circuits never seen fall back to the global value (47 stops in the
  leave-one-season-out test, MAE 5.6 s).

## 2. Safety car and virtual safety car

> **2026 season (Milestone 21):** `safety_car` v2 (2026-12-18) is fitted on 2023–2026, each 2026 race counted 10 times. On races 12–23 of 2026 it beat v1's specification (log loss 0.145 against 0.149) but not a constant rate (0.139). Pit loss and overtaking were not changed. See [`season-check.md`](season-check.md).

**Unit:** each race lap that starts under green; event: race control deploys an SC
(45) or VSC (29) on that lap. One deployment happened during a neutralisation and 10
red flags were counted; neither is modelled. Lap-time inference of neutralisations
matched only 77 % of deployments, so the model uses 2023–2025, the seasons with race
control messages, not 2018–2022.

**Model:** a logistic hazard. Lap 1 adds +1.98 (log odds), a restart (first two laps
after a neutralisation) +0.85, rain +0.82; the rate falls with race phase. Each
circuit gets an offset shrunk toward the field: from −1.0 at the Hungaroring to +0.74
at Albert Park. 92 % of lap-1 deployments and 55 % of later ones were full safety
cars.

Leave-one-season-out (each season predicted by a model of the other two):

| | Constant rate | **Logistic** |
|---|---|---|
| Per lap, all (3,996 laps): log loss / Brier | 0.0926 / 0.0182 | **0.0868 / 0.0178** |
| Lap 1 (68 laps, 12 events): log loss | 0.724 | **0.480** |
| Later laps: log loss | 0.0816 | **0.0800** |
| "At least one more" from the start (70 races, 61 % had one): log loss | 0.689 | **0.633** |
| from 25 % distance (39 %) | 0.755 | **0.648** |
| from 50 % distance (30 %) | 0.648 | **0.539** |
| from 75 % distance (16 %) | 0.458 | **0.364** |

Predicted probabilities follow observed rates across ten bins. The predicted chance
of at least one more deployment is 2–10 points above the observed share, because it
assumes every remaining lap starts under green.

**Limitations:** 74 events are few. Beyond lap 1, the gain over a constant rate is
small, and circuit offsets carry wide uncertainty: Albert Park's +0.74 rests on three
races. Rain is the station's rain flag at the lap's start, not a forecast.

## 3. Overtaking

**Unit:** a car and the car directly ahead, on the same lap, within 3 s at the line,
on a lap clean for both (green throughout, neither pits); outcome: order at the next
line. 5.2–6.5 % of such pairs end in a pass.

**Model:** logistic on the gap (−2.35 per second), DRS available (+0.94), the extra
pass rate under 0.5 s (+3.52 per second below 0.5), the corrected-pace difference
over recent laps (−1.31 per second the follower is faster) and the tyre model's
difference for the lap (−2.68 per second), plus a circuit offset. Monaco is −1.74,
Austin +0.55. The tyre component is refitted in each training split. The version
with the under-0.5 s term was chosen on 2023–2024 cross-validation (log loss 0.1524
vs 0.1538).

| | Circuit rate (baseline) | **Logistic** |
|---|---|---|
| CV 2023–2024 (20,676 pairs): log loss / avg. precision / ROC AUC | 0.240 / 0.06 / 0.48 | **0.152 / 0.49 / 0.91** |
| Forward 2025 (12,266 pairs) | 0.206 / 0.05 / 0.53 | **0.127 / 0.53 / 0.91** |
| Unseen circuits (32,942 pairs) | 0.226 / 0.05 / 0.41 | **0.146 / 0.48 / 0.90** |

2025 by subgroup: within DRS range 11 % of pairs pass (average precision 0.60); at 1–3
s 0.9 % (0.21); when the follower is at least 0.5 s faster, 23 % (0.77).

**Version 2 against version 1.** Version 1 was trained on feature set `lap` v2, with 44
in-laps counted as clean (decision X8) and the tyres of nine races dated one lap early (X9).
Version 2 removes both faults; the model's form is the same. In cross-validation log loss
falls from 0.1575 to 0.1534 without the in-laps and to 0.1524 with the right tyres. On 2025
it is the same: 0.1264 and 0.1266. `safety_car` uses no tyre data: its training rows are
identical, so it was not retrained. Neither were `pit_loss` and `weather`.

**Calibration:** in 2025 the model over-predicts in the middle range. Predictions of
about 12 % came true 7 % of the time, and of 4 %, 2 %. The top tenth (predicted 39 %,
observed 36 %) is within 3 points. 2025 had fewer passes than 2023–2024 (5.2 % vs
6.5 % of pairs).

**On fresh tyres the model expects too few passes** (Milestone 38): 27.5 % against 35.5 % real in 2024 for a car on a set at
least 8 laps fresher. Two terms for the tyre ages correct most of it, but made the advice change its mind too often and are off:
[simulation.md](simulation.md).

**Limitations**

* A pass is a change in the order at the line: a pass and re-pass within the lap
  counts as none, and passing a car that is slow for a reason the data does not show
  (damage) counts as an overtake.
* Pairs with a pit stop, a neutralisation or rain are excluded; the simulator must
  treat those separately.
* Team orders are not distinguished from racing passes.

## 4. Weather and track

From the circuit's station (one sample a minute; 16 of 70 races had rain at some
point, 4.8 % of readings):

**Track temperature:** `trend` adds, per horizon, a constant, the change over the last
10 minutes and the track–air difference to the current value. The constant removes
persistence's steady bias (tracks cool during races: −0.8 °C at 30 minutes, left out
seasons). The 10-minute change partly reverts (coefficient −0.24 at 30 minutes).

| MAE (°C) | 5 min | 10 min | 20 min | 30 min |
|---|---|---|---|---|
| Persistence, leave-one-season-out | 0.62 | 0.90 | 1.32 | 1.66 |
| **Trend**, leave-one-season-out | 0.62 | **0.89** | **1.27** | **1.54** |
| Persistence, 2025 | 0.50 | 0.70 | 1.05 | 1.31 |
| **Trend**, 2025 | 0.51 | 0.71 | 1.05 | **1.29** |

Interval coverage, leave-one-season-out: 0.79–0.80 (80 %) and 0.94–0.95 (95 %). In
2025 temperatures were steadier and the intervals over-cover (0.88–0.90 / 0.97–0.98).

**Rain:** probability that the station reports rain at the horizon.

| Log loss, leave-one-season-out | 5 min | 10 min | 20 min | 30 min |
|---|---|---|---|---|
| Climatology (circuit's share of rainy readings) | 0.202 | 0.198 | 0.196 | 0.197 |
| Raining-now table | 0.088 | 0.117 | 0.139 | 0.149 |
| **Logistic** (rain now, rain in last 10 min, humidity, pressure change) | **0.080** | **0.106** | **0.127** | **0.134** |
| Onset only (dry for 10 min): climatology / **logistic** | 0.078 / **0.047** | 0.096 / **0.069** | 0.116 / **0.089** | 0.121 / **0.099** |

2025 gives the same ordering: logistic log loss 0.098–0.139 against 0.112–0.161 for
the table and 0.204–0.219 for climatology.

**Limitations**

* **No forecast.** Station data can say rain continues; it says little about rain
  that has not started. Onset predictions are only modestly better than climatology,
  through humidity. A weather forecast service would be needed for strategy around
  rain beyond a few minutes; that would be a new external source and needs its own
  decision.
* Rain at the station is not the same as a wet track (drying, rain at one end of a
  long circuit).
* Track temperature beyond 30 minutes, and air temperature, are not modelled.

## Reproducing

```powershell
.\.venv\Scripts\apex models aux train
.\.venv\Scripts\apex report models
```

The v1 rows record the code version they were built with: `-dirty`, because they
were trained from uncommitted code before the Milestone 10 commit.
