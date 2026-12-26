# Live strategy and alerts (Milestone 19)

How advice and alerts are produced while a race goes on. Builds on
[live mode](live_mode.md). Replay, simulated and live races use the same code.

## Targets, declared before any measurement

Designed on 2023–2024, then frozen; 2025 is run once. All feeds are SIMULATED.

| What | Target |
|---|---|
| Time from the message that triggers it to the advice, 95 % | 5 s for a car, 10 s for a team |
| Race picture while a calculation runs | never more than 1 s behind |
| Cost of the delay against instant advice | at most 0.05 simulated points per decision |
| Steadier advice | at least a third fewer flips, at a cost of at most 0.05 points per decision |
| Undercut alerts | the rival stops within 3 laps at least 1.5 times as often as usual, and the 90 % interval of the difference lies above zero |
| Number of alerts | at most 1 per lap per car on average |
| The same recording played twice | the same advice and alerts |

A *flip* is advice for the next lap (stop, or stay out) that contradicts what the advice before
it had planned for that lap, when the car has not stopped in between.
*Usual* is the share of all moments with a rival close enough behind to be a threat.

> **Made before the correction of early tyre stints** (2026-12-17, decision X9). In nine races
> the new tyre was dated one lap early. The results below are as measured then. **Milestone 29
> measured them again on 2026-12-22** ([`results-refresh.md`](../models/results-refresh.md)): no target turned from met
> to missed. The tests that
> were, in [`pit_windows.md`](../models/pit_windows.md) and
> [`strategy_optimiser.md`](../models/strategy_optimiser.md), changed little.

## How it works

1. `AdviceListener` notices what calls for advice, freezes a copy of the race and hands it to a
   worker. The race picture moves on while the worker calculates.
2. A newer lap of our car, a change of the track status or a correction of the data makes a
   running calculation useless: it is dropped and started again from the new situation. Other
   events wait for it to finish.
3. The result joins the race at the next step. `AdviceDesk` decides what it means for the advice
   in force and notes every change of status.
4. Alerts come from three places: events (at once, without any calculation), the advice, and the
   rival profiles calculated beside it.

## Rules

**When advice is recalculated.** At every lap our car completes, and two seconds after a change
of the track status, a stop of a car within two places or a penalty, as in a
[replay](../models/recommendations.md). Also when data were corrected and when the feed is good
again.

**Steadier advice.** What is held is the *call*: stop on the next lap for a given tyre, or stay
out. It stays unless another call is better by more than `keep_margin` points *and* by more than
`keep_z` standard errors, on the same random draws. Later stops are not held: they always come
from the best fresh plan that makes the call. The plan advised before is simulated only when no
fresh plan makes its call. The call is not held

* when the track status has changed since,
* when our car has stopped, or
* when the earlier plan cannot be driven any more (tyre life, or the two-compound rule).

The record names the kept call and the plan that scored higher.

**What becomes of advice.** Stored advice is never changed; its history is a list in
`live.advice_status`.

| Status | Meaning |
|---|---|
| in force | the newest there is |
| replaced | newer advice was issued |
| followed | it said to stop, and the car entered the pits on that lap |
| expired | its lap is over, or nothing newer came for too long |
| withdrawn | its basis is gone: corrected or interrupted data, or our car did something else |

OpenF1 reports a stop when the car has left the pits, so `followed` can come after `expired`.
Corrected means that a crossing time known before moved by more than 0.5 s or disappeared, or
that the tyre of a known stint changed, for our car or one within two places. Advice outlives an
interruption of the data by ten seconds.

**Alerts.** Each has an urgency (`act`, `watch`, `info`), a reason, an end, and a basis: `fact`
(observed), `prediction` (a model says so) or `data` (about the feed).

| Alert | Raised when | Basis |
|---|---|---|
| pit now | the advice in force calls the car in on this lap | prediction |
| track status | safety car, virtual safety car, red flag, green again | fact |
| undercut threat | a car behind would gain the place by stopping first (chance at least 80 %) and may stop within 3 laps (at least 10 %). **Off by default: it failed its test**, see the results | prediction |
| undercut chance | our car would gain a place by stopping first (chance at least 60 %) | prediction |
| rival stop | a car within two places has stopped | fact |
| penalty | for our car or one within two places | fact |
| rain | measured at the track | fact |
| pace loss | unusual for this car; the cause is not known and not claimed | prediction |
| data problem | the feed is not good enough for advice | data |

An open alert is not repeated. A predicted one that has ended rests for five laps; "pit now"
never rests. What is older than two minutes when it arrives, for example after an outage, updates
the race but raises no alert.

## Test results

Models fitted on 2023–2024; 2025 (20 dry races) run once after the freeze. Costs are simulated in
a replay world (HYPOTHETICAL); positive means better than fresh, instant advice. Reports:
`data/reports/live_advice_2025.json` (local).

| Test | Target | 2023–2024 (design) | 2025 |
|---|---|---|---|
| Flips, held against fresh advice | at least 33 % fewer | 48 % fewer (304 → 159) | 46 % fewer (212 → 115): met |
| Points per decision from holding | not below −0.05 | +0.001 (−0.002 to 0.005) | −0.004 (−0.008 to 0.000): met |
| Points per decision from a delay of 8 s | not below −0.05 | −0.002 (−0.006 to 0.002) | +0.001 (0.000 to 0.003): met |
| Rival stops within 3 laps after an undercut alert | at least 1.5 times as often as usual | 1.27 times | **0.68 times (5.5 % against 8.1 %): missed** |

2025: 4,394 decisions, 12,178 moments with a rival close behind, 532 undercut alerts. Brackets
are 90 % intervals.

**Undercut threats failed.** On 2023–2024 no pair of thresholds met the target in both seasons;
the best was frozen. On 2025 the rival stopped *less* often than usual after an alert (difference
−4.4 to −0.7 percentage points). The stop forecast is reliable for small chances but far too sure
for large ones. (Correction, Milestone 27: most of that excess is faulty tyre data in two races, see
[`stop-forecast.md`](../models/stop-forecast.md); without them the alerts fail just the same, for a
reason not yet known.) These alerts are
therefore no longer raised unless `AlertConfig.threats` is set. The rule and its thresholds are
unchanged. The numbers behind it stay visible in the rival profiles, as predictions.

**Timing and repeatability**, 2025, each race alone on the machine (Windows laptop, 28 threads):

| Test | Target | Result |
|---|---|---|
| Wait for advice, one car (3 races, 178 pieces) | 95 % within 5 s | 4.9 s: met, narrowly. Typical 2.6 s, slowest 7.3 s. Measured again in Milestone 43: 5.6 s, over the limit |
| Wait for advice, a team (3 races, 225 pieces) | 95 % within 10 s | 8.8 s: met. Typical 4.7 s, slowest 17.0 s |
| Race picture behind, at true speed (15 min each, one car and one team) | at most 1 s | 0.24 s and 0.26 s, with 23 calculations running beside: met |
| Races with a bad feed played twice (7 for a car, 4 for a team) | identical | 11 of 11 |
| Alerts per lap and car | at most 1 | 0.33 for a car, 0.28 for a team; at most 0.54 in one race |

The wait includes up to two seconds in which messages of the same moment are collected. Eight of
the 178 single-car waits were over 5 s, six of them in one race (2025-16).

**The first 2025 run stopped early.** The evaluation chooses the cars it scores by their order
on lap 11, which OpenF1 lacks for Miami. It now uses the next lap there is; in the other 69
stored races the choice is the same. The first run ended before any score was summarised or
shown, and nothing about the advice was changed.

**Reproducing.** 2025 may only be used to repeat these numbers, not to choose settings.

```powershell
.\.venv\Scripts\apex live evaluate-advice --train-seasons 2023 2024 --test-seasons 2025 --workers 7
.\.venv\Scripts\apex live evaluate-timing --kind measure --events 2025-03 2025-10 2025-16
.\.venv\Scripts\apex live evaluate-timing --kind repeat --events 2025-03 2025-10 --workers 2
```

## Limits

* No real live session has been followed. All numbers come from stored races sent as if live.
* OpenF1 reports a stop only after the car has left the pits. "Pit now" can therefore still show
  while the car is already in the pit lane.
* Costs come from the simulator and share its weaknesses; see the
  [optimiser's limits](../models/strategy_optimiser.md).
* Only undercut threats were tested against what happened. The other predicted alerts (undercut
  chance, pace loss) were not.
* Advice assumes a dry race without a red flag, as in the optimiser.
* The waiting times hold for this machine. A slower one would probably miss the car target.
