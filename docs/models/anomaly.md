# Model card: performance anomaly detector, version 3

> **2026 season (Milestone 21):** `anomaly` v4 (2026-12-18) has the same settings, fitted on the errors of `pace` v4; its threshold stays 10.5. Its alarm rates were not tested again. See [`season-check.md`](season-check.md).

Registered as `ml.model_version` `anomaly` v3 (2026-12-17), for use with `pace` v3
only (its tyre adjustment). Numbers come from `data/models/pace/v3/evaluation.json`
(section `anomaly`). Version 2, for `pace` v2, learned tyres dated one lap early in nine races
(decision X9). Version 1, for `pace` v1, learned from some pit in-laps (decision
X8); the thresholds are the same and the checks below hardly differ.

## What it does

It flags a car that has been running slower than its own tyre- and fuel-corrected
pace of a few laps earlier, for several laps in a row:

* `r = y − m`: lap time minus the tyre model's value (inside the pace model).
* Reference: median `r` of the car's clean laps 3 to 11 laps back.
* `z`: the lap's `r` minus the reference, standardised by a scale model.
* A one-sided CUSUM adds `min(z, 2.5) − 0.5` per clean lap and raises an alarm
  above a threshold, then restarts. One very slow lap (a mistake) cannot raise an
  alarm alone; laps that are not clean are skipped.

An alarm is an **inference**, not a diagnosis: it says the car is slower than its own
recent corrected pace, not why. Damage, a failing part, tyres dropping off and a
driver managing pace all look the same in lap times.

The pace model's own residuals were tried first and do not work: its history adapts
within two or three laps, so a sustained loss disappears from them (decision P5).

## Validation

There are no labelled anomalies in the data, so three checks.

### 1. Alarm rate on real races

Thresholds were chosen on 2023–2024 (963 car-hours of clean running, out-of-fold)
for three target rates and applied to 2025 (515 car-hours):

| Target (per 10 car-hours) | Threshold | 2023–2024 | 2025 |
|---|---|---|---|
| 1 | 10.0 | 0.92 | 1.01 |
| 2 | 8.0 | 1.87 | 2.14 |
| 5 | 5.5 | 4.96 | 5.11 |

10 car-hours is roughly a third of one race's running for the whole field. On real
races alarms cluster in the last laps before a pit stop: tyres dropping off faster
than the tyre model's concave curve. These are real losses of pace, so the rates
above are an upper bound on false alarms, not false alarms.

### 2. Injection test (2025, 419 cars)

A loss per lap was added to each car's laps from a random lap on (at least 5 clean
laps before it and 10 after), the pace model rescored the altered race, and an alarm
within 10 clean laps of the onset counts as a detection:

| Loss per lap | Target 1 / 10 car-h | Target 2 | Target 5 |
|---|---|---|---|
| none (chance) | 3 % | 5 % | 13 % |
| 0.3 s | 6 % | 12 % | 24 % |
| 0.5 s | 13 % | 19 % | 38 % |
| 1.0 s | 36 % (median 6 laps) | 57 % (6) | 79 % (4) |
| 2.0 s | 91 % (6 laps) | 95 % (5) | 97 % (3) |

Lap-to-lap noise is about 0.5 s, so losses below about 1 s/lap are not reliably
detectable from lap times within 10 laps at any useful alarm rate.

### 3. Retirements (2023–2025)

Retirements were classified from race-control messages (decision P6). Jolpica
records no cause for 2024–2025, so it could not be used.

| Target | Incident retirements with an alarm in the last 10 scored laps | Others | Finishers (chance in 10 laps) |
|---|---|---|---|
| 1 / 10 car-h | 0 of 17 | 2 of 86 (2 %) | 2 % |
| 2 / 10 car-h | 1 of 17 | 5 of 86 (6 %) | 5 % |
| 5 / 10 car-h | 2 of 17 | 13 of 86 (15 %) | 12 % |

Alarms before retirements without an incident message are no more frequent than for
cars that finished. Most such retirements are sudden (a failure on one lap) or the car
was already slow before the last 10 laps. **The detector gives no early warning of
retirements.**

## Registered operating point

The registered detector (refitted on all seasons' out-of-fold errors) uses the 1 per
10 car-hours target: threshold 10.5. A user who wants more sensitivity can pick a
lower threshold from the table above and accept more alarms.

## Limitations

* **Weak for small losses**: about 1 s/lap is the smallest loss detected in most
  cases, after about 6 laps.
* **Cannot separate causes.** Tyre drop-off dominates the alarms on real races. A
  tyre model with a cliff term (Milestone 13 work) would remove much of that
  background and make the detector more sensitive.
* **Lap times only.** Telemetry (speed-trap and straight-line speed, already
  aggregated per lap for some sessions in Milestone 5) could catch power losses that
  lap times hide; not used yet.
* **Needs history:** nothing before 3 reference laps, 3 laps back.
* Calibrated on 2023–2025 dry races.
