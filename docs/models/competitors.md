# Model card: competitor profiles and the rival stop forecast (Milestone 15, M06)

At the end of any dry lap, `apex competitors show` describes every other running car as seen
from ours. Three kinds of statement are kept apart, in the output, the code and the database:

* **Facts:** position, gap, tyre and age, stops, compounds used, penalties.
* **Inferences:** pace against our car, time lost to tyre age, traffic, battles, unusual pace
  loss. Each says what it rests on.
* **Predictions:** chance of a stop, its likely lap and tyre, chance of covering our undercut,
  chances of an undercut either way.

Fuel load, engine mode and tyre sets left are listed as **unknown**: no public source shows
them. Decisions C1–C6 in the architecture record the design.

**In short:** rival stops are forecast better than by the average rate, the usual plan and
the previous stop model alone, though on 2025 the gain over that model is too small to be
certain. Four of five accuracy targets were met; reliability missed its limit by a hair
(0.031, limit 0.030). The forecast did **not** improve the pit-decision optimiser or, on 2025,
the undercut predictions, so both keep their previous method.

> **Made before the correction of early tyre stints** (2026-12-17, decision X9). In nine races
> the new tyre was dated one lap early. The results below are as measured then. **Milestone 29
> measured them again on 2026-12-22** ([`results-refresh.md`](results-refresh.md)): no target turned from met
> to missed. The tests that
> were, in [`pit_windows.md`](pit_windows.md) and
> [`strategy_optimiser.md`](strategy_optimiser.md), changed little.

## Facts

Read from the race as it stood at the end of the lap. What was not observed stays empty:
the new tyre of a car in the pit lane, an unrecorded stop count, the gap of a lapped car (an
estimate is given under inferences). The race snapshot fills such gaps with assumptions for
the simulator; those never appear as facts.

**Penalties** (C1) come from the stewards' race-control messages. All 16,850 messages of
2023–2025 were read: 169 issued, 23 served, none left unread. "Served" messages exist only
in 2025, so for 2023–2024 it is unknown whether a penalty was served.

## Inferences

| Inference | Rule |
|---|---|
| Pace against our car | Median corrected pace of the last clean laps (M04's estimate), as a difference with an 80 % interval; needs 3 clean laps of both cars |
| Time lost to tyre age | M01's tyre curve for the field at that age, not measured on this car |
| Traffic | Median gap to the car ahead over 3 green laps: up to 1 s `following`, up to 2 s `dirty air`, else `clean air` |
| Battle | The same car ahead, within 1 s at the line, on all 3 laps. It shows a car that stayed close, not an attempt to pass |
| Queue | Cars each within 1.5 s of the next |
| Unusual pace loss | An alarm of the registered anomaly detector in the last 5 laps. **No cause is given**: damage, worn tyres and tyre saving look the same in lap times |

The traffic and battle limits are fixed rules. There are no labels to test them against.

## Rival stop forecast

The registered stop policy (`stop_policy` v1 in these tests, now v4) gives the chance of a stop
on one lap. The
forecast rolls it forward to the flag, with the chance that a safety car comes out or ends.
It then shifts all chances of a race by how many green-flag stops that race has had so far
against how many the policy expected (10 pseudo-stops pull the shift towards zero). Only laps
that the whole field has completed count.

Chosen on 2023–2024, each season forecast from the other (37,240 car-laps, 36 races):

| Idea | Gain in log loss, stop within 5 laps (90 % interval) | Decision |
|---|---|---|
| Learn from the season so far | +0.0003 (−0.0045 to 0.0051) | dropped |
| Team habits | +0.0001 (−0.0006 to 0.0009) | dropped |
| **Learn from the race so far** | **+0.0246 (0.010 to 0.045)** | kept |

The third idea was not in the approved plan; it was added after the first two failed.

### Results on 2025

Fitted on 2023–2024, design frozen, run once. 23,037 forecasts in 22 dry races.

| Stop within | Real | Average rate | Stop policy | **With this race** |
|---|---|---|---|---|
| 1 lap | 2.8 % | 0.1284 | 0.1188 | **0.1172** |
| 3 laps | 8.4 % | 0.2884 | 0.2572 | **0.2539** |
| 5 laps | 13.9 % | 0.4037 | 0.3530 | **0.3488** |
| 10 laps | 27.3 % | 0.5872 | 0.4873 | **0.4855** |

(Log loss, lower is better.)

| Target (declared before the run) | 2025 | |
|---|---|---|
| Stop within 5 laps beats the average rate | 0.349 against 0.404 | **Met** |
| … and the current stop model | 0.349 against 0.353; gain 0.004 (−0.006 to 0.015) | **Met**, not certain |
| Average gap predicted against real at most 3 points | 3.1 points (stop policy alone 5.4) | **Missed** |
| Next stop lap closer than the usual plan | 6.3 against 7.6 laps off (gain 0.6 to 2.0) | **Met** |
| Next tyre right more often than the most common one | 63 % against 41 % | **Met** |
| Penalty messages all read correctly | 192 read, 0 unread | **Met** |
| Identical profile with later events removed | 65 of 65 race states | **Met** |
| All rivals in under 5 s | slowest 3.8 s, median 0.7 s | **Met** |

The forecast still expects too many stops in 2025: 15.4 % within 5 laps against 13.9 % real.
Corrections of it were tested in Milestone 27 and not adopted; two races with faulty tyre data cause most
of the overconfidence ([`stop-forecast.md`](stop-forecast.md)).

## Where the forecast is not used

* **Pit-decision optimiser.** On 2023–2024 it changed nothing: +0.003 points per decision
  (−0.013 to 0.019) over 747 decisions, and race forecasts 0.006 places worse (−0.018 to
  0.004). The optimiser keeps the stop policy.
* **Pit windows** (C6). Replacing the usual plan by the forecast next stop improved undercut
  predictions on 2023–2024 (Brier 0.238 → 0.204 raw, 0.196 → 0.186 corrected). On 2025 it did
  not hold: corrected Brier 0.209 against 0.201, missing the limit that the current method
  meets. By the rule in the plan it is not used. `apex strategy backtest --forecast-plans`
  repeats the experiment. `window_calibration` v3 belongs to it and must not be used; v5 is
  the correction of the current method.

So the undercut chances in a profile rest on the circuit's usual plan, while its next-stop
forecast does not. The two can disagree.

## Limitations

* Dry running only; laps with a car on wet-weather tyres are declined. Undercut chances are
  given only under green and within 5 s.
* 2025 is not a fully clean test: earlier milestones were scored on it. The stop policy was
  known to expect too many stops in 2025 before this design was made.
* Windows of car-laps whose outcome is unknown (retirement or red flag first) are not scored.
* The next-stop error counts only cars that did stop again. The usual-plan comparison covers
  the 85 % of those for which the plan still has a stop.
* 2025 Miami has no data for 23 of its 57 laps in our source.
* Models used by `competitors show` may have been trained on seasons that include the race;
  the stored assumptions say so. The evaluation refits them.

## Reproducing

```powershell
.\.venv\Scripts\apex competitors show --event 2025-05 --driver norris --laps 18-19
.\.venv\Scripts\apex competitors evaluate --output data\reports\competitors_2025.json
.\.venv\Scripts\apex strategy backtest --forecast-plans
```
