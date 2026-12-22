# Results measured again (Milestone 29)

Five results were measured before three later corrections:
- the tyres dated a lap early in nine races (decision X9);
- the tyre history of Milestone 28 (decision N15);
- stop policy v3.

On 2026-12-22 they were run once more with today's code, data and models. Nothing was tuned or
changed for this. **2025 had been scored before, so every number here is "already seen":** it
describes the system as it is today and is not new evidence that it works.

Reports: `data/reports/m29/` (local). The earlier documents keep their tables as they were measured
then.

## In short

- **No target flipped from met to missed.**
- Two speed results improved:
  - the team decision moved from missed to met;
  - the slowest single recommendation would be met as well, but two runs disagree, so that result is not settled.
- The on-time advice test still meets its limit but is now much closer to it.
- The replay check "later events removed" had become out of date in Milestone 19. Done the old way it
  now fails. Done correctly, it matches every record.

## Race simulation (Milestone 12, `simulate evaluate`, 21 races of 2025)

| Setting | RPS then → now | MAE (places) then → now | Cov. 50 % | Cov. 80 % |
|---|---|---|---|---|
| Known strategies | 0.1098 → 0.1098 | 2.83 → 2.83 | 45.8 → 46.5 % | 77.1 → 77.3 % |
| Assumed strategies (pre-race) | 0.1172 → 0.1173 | 3.08 → 3.07 | 44.4 → 43.9 % | 77.6 → 77.6 % |
| Grid order | 0.1244 → 0.1244 | 3.22 → 3.22 | 50.6 % | 75.9 % |

| Target | Then | Now | |
|---|---|---|---|
| Beat the grid in the pre-race setting (MAE) | 3.08 against 3.22 | 3.07 against 3.22 | met |
| Pre-race 50 % interval within 5 points of 50 % | 44.4 % | 43.9 % | **missed** |
| 2,000 iterations × 20 cars × 56 laps under 5 s | 0.38 s | 0.27 s | met |

## Rival forecasts (Milestone 15, `competitors evaluate`)

There are 21 races now instead of 22. Belgium 2025 has been left out of the stop rows since
Milestone 28, so the forecasts are scored on 22,170 car-laps rather than 23,037.

| Target | Then | Now | |
|---|---|---|---|
| Stop within 5 laps beats the average rate (log loss) | 0.349 against 0.404 | 0.334 against 0.402 | met |
| … and the stop model alone | 0.349 against 0.353 | 0.334 against 0.341 | met |
| Average gap predicted against real at most 3 points | 3.1 points | 3.2 points | **missed** |
| Next stop lap closer than the usual plan | 6.3 against 7.6 laps off | 6.3 against 7.8 laps off | met |
| Next tyre right more often than the most common one | 63 % against 41 % | 63 % against 41 % | met |

The stop model alone gains most (0.353 → 0.341). Most of that is version 3, fitted on the corrected stop
rows, and the loss of Belgium. The two can't be separated here.

## Team decisions (Milestone 16, `strategy team-evaluate`, 569 decisions in 20 races)

| Target | Then | Now | |
|---|---|---|---|
| Double-stop error below "no extra loss" | 4.40 s against 4.59 s | 4.40 s against 4.59 s | met |
| Joint at least as good as separate (team points per decision) | +0.042 | +0.030 (+0.012 to +0.047) | met |
| No car loses more than 0.5 points in the forecast | worst −0.49 | worst −0.40 | met |
| Under 10 s per decision | 10.9 s | 6.3 s | met |

The gain from deciding together is smaller but still clear of zero: +0.23 where the two plans
differ, against +0.32 then. The speed result is from the same command with 12 processes and nothing else running.
It rests on one run and on this machine.

## Advice on time and replay checks (Milestone 17)

| Target | Then | Now | |
|---|---|---|---|
| Deciding on time at most 0.05 points worse per decision | +0.003 (−0.034 to +0.033) | −0.031 (−0.073 to +0.003) | met |
| Same race replayed twice, with a pause, another speed and a jump: identical | 156 of 156 records | 156 of 156 records | met |
| Later events removed: identical, given the same previous advice | 41 of 41 records | 41 of 41 records | met |
| Every part filled, or unknown with a reason | 156 of 156 records | 156 of 156 records | met |

**On time.** The same 375 decisions now lose 0.031 points each, against a gain of 0.003 then. The
same next lap is advised 96.0 % of the time (96.5 % then). Without recalculating between laps, the
cost is −0.143 (−0.108 then).

About a third of the change comes from Montreal 2025 (−4.7 of −12.7 points in all). That is one of
the races where most of the field stopped under a late safety car, which the replay world handles
badly. The rest is spread over other races, nearly all of them decisions with the same next action
and a different later plan. **It can't be traced to one of the three corrections.**

**Later events removed.** Since Milestone 19 a recommendation depends on the advice in force before
it: the plan is kept unless another is clearly better, and the record says so.

The check written for Milestone 17 recalculates each record with no previous advice. Run unchanged
it now matches only 23 of 41 records (Norris 3 of 14, Russell 16 of 17, Ferrari 2 of 6, McLaren 2 of 4):
- in the cars' records, only the note of the previous advice differs;
- in three team records the advice itself differs, because without the history it does not keep to the calls made before.

Given the same previous advice that the replay used, all 41 records are identical. Later events
still don't change the advice. The check itself was out of date. The script used is
`data/reports/m29/replay_check.py`.

**Speed is not settled.** The slowest recommendation must be under 5 s for a car and 10 s for a team. It was
5.3 s and 10.2 s, narrowly missed. Measured as before, it is now 3.2 s and 6.1 s. A third run, which also
timed the extra recalculations of the corrected check, gave 3.2 s and 13.7 s. Times on this machine vary
more than the target's margin. The earlier verdict (narrowly missed) stays until a dedicated speed run settles it.

## Live advice (Milestone 19, `live evaluate-advice`, 4,394 decisions in 20 races)

| Target | Then | Now | |
|---|---|---|---|
| Flips, held against fresh advice, at least 33 % fewer | 46 % fewer (212 → 115) | 50 % fewer (222 → 110) | met |
| Points per decision from holding, not below −0.05 | −0.004 (−0.008 to 0.000) | −0.001 (−0.006 to +0.005) | met |
| Points per decision from a delay of 8 s, not below −0.05 | +0.001 | +0.001 | met |
| Rival stops within 3 laps after an undercut alert, 1.5 times as often as usual | 0.68 times | 0.77 times (6.2 % against 8.1 %) | **missed** |

The undercut alerts still fail and stay switched off. The waiting times of Milestone 19 (95 % within
5 s and 10 s) were not run again: they measure computing time, which the corrections don't touch.

## Also done

- The Docker image was rebuilt with the current code. Started from it, the API answered with a healthy
  database at schema 0019, and the dashboard answered. The containers were then stopped.
