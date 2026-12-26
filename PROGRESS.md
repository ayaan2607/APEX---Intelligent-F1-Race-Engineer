# APEX progress

Last updated: 2026-12-26.

## Status

| Milestone | Status |
|---|---|
| 0–13 | Done, committed and pushed (last: `2cb2289`, calibration step) |
| 14 M05 context-aware optimiser | Done, committed and pushed, awaiting review |
| 15 M06 competitor profiles | Done, committed and pushed, awaiting review |
| 16 M07 team decisions | Done, committed and pushed, awaiting review |
| 17 Replay, recommendation records, audit | Done, committed and pushed, awaiting review |
| 18 Live data ingestion | Done, committed and pushed, awaiting review |
| 19 Live strategy and alerts | Done, committed and pushed, awaiting review |
| 20 API, dashboard, deployment | Done, committed and pushed, awaiting review |
| 21 Season check on 2026 | Done, committed and pushed, awaiting review |
| 22 Stops under SC/VSC, 2026 pit losses | Done, committed and pushed, awaiting review |
| 23 In-season neutralised share | Done, committed and pushed, awaiting review |
| 24 Stop losses at the same moment | Done, committed and pushed, not adopted, awaiting review |
| 25 Learned stint limits | Done, committed and pushed, not adopted, awaiting review |
| 26 In-season tyre wear | Done, committed and pushed, not adopted, awaiting review |
| 27 Rival-stop forecast | Done, committed and pushed, not adopted, awaiting review |
| 28 Tyre history, close racing | Done, committed and pushed, Part A built, Part B not adopted, awaiting review |
| 29 Results measured again | Done, committed and pushed, awaiting review |
| 30 Ghost Simulation, historical | Done, committed and pushed, awaiting review |
| 31 Advanced ghosts | Done, committed and pushed, awaiting review |
| 32 How far a ghost can be trusted | Done, committed and pushed, awaiting review |
| 33 Closing up behind a safety car | Done, committed and pushed, not adopted, awaiting review |
| 34 Ghosts that follow a race | Done, committed and pushed, off by default, awaiting review |
| 35 Age of new tyres in the simulator | Done, committed and pushed, not adopted, awaiting review |
| 36 What a simulated pit stop costs | Done, committed and pushed, caution rule adopted, awaiting review |
| 37 Tyre-age correction with the caution rule | Done, committed and pushed, not adopted, awaiting review |
| 38 Live faults, cheap stops, tyre freshness | Done, committed and pushed, live faults fixed, the two planner changes not adopted, awaiting review |
| 39 Replay that decides again, cheap stops retested | Done, committed and pushed; replay usable, cheap stops not adopted, awaiting review |
| 40 Rivals react to a new safety car | Done, committed and pushed; adopted, awaiting review |
| 41 Rivals on nearly new tyres | Done, committed and pushed; not adopted, awaiting review |
| 42 First safety-car laps corrected alone | Done, committed and pushed; adopted, awaiting review |
| 43 Cheap safety-car stops, live speed | Done, committed and pushed; not adopted, awaiting review |
| 44 One race screen, clear controls | Done, committed and pushed; awaiting review |

## Milestone 44

The dashboard is now one race screen under the user's control (`docs/architecture/dashboard.md`): choose race and driver, start at lights out at 1x, controls on top, pit call,
rivals and what-if together. Advice itself is unchanged. Faults fixed on the way: replays began up to an hour before the race, another run was shown as one's own, a jump
waited for the calculation and got no call until the next lap, and the lap slider undid clicks. In a browser test with 40 clicks on the lap buttons, all 40 arrived, once each.
No migration, no new models, no new packages.

## Milestone 43

Cheap safety-car stops were to be tested once more, now that simulated rivals react better (`docs/models/strategy_optimiser.md`). The first target was speed, and it was
**missed**: with the option on, 95 % of live advice for one car arrives within 6.4 s (limit 5 s). So it stays **off**, and whether the advice would be better was not scored.
Measured along the way: today's advice misses the limit as well, 5.6 s against 4.9 s in Milestone 19. No code changed; no migration, no new models.

## Milestone 42

The stop model now corrects its chances on the first lap of a safety car, one value for tyres at most five laps old and one for older ones, on top of the unchanged
model (`docs/models/stop-forecast.md`, decision X14). First safety-car laps are forecast 11.0 % better and every other lap is identical. Simulated rivals on nearly new
tyres now stop 8.2 % of the time within three laps (before 22.9 %, real 5.7 %). All targets, frozen before scoring, were met, so it is **on** as `stop_policy` v4. The
advice did not get clearly better or worse: +0.002 to +0.005 points per decision, −0.007 per lap through whole races. Changes of mind in 2025 were exactly at their
limit (29). All seasons were already seen. The tests found that the fit failed without cars in one of the groups; fixed without changing any scored value. No migration.

## Milestone 41

The stop model got its own terms for rivals on tyres at most five laps old when a safety car comes out (`docs/models/stop-forecast.md`, decision X13). Such cars
stop 5.7 % of the time in reality and 22.9 % in the simulator; with the terms 10.1 %. Forecasts of first safety-car laps got 9.9 % better, but later safety-car and VSC laps
1.55 % worse (limit 1 %). One frozen target missed, so it stays **off**, and advice was not scored. All seasons were already seen. A version that corrects only
the first laps looks better but was found after scoring. No migration, no new models.

## Milestone 40

When a simulation starts on the lap a safety car or VSC comes out, rivals now react to it at once (`docs/models/simulation.md`, decision S11). Before, they
stopped far too rarely: 23.0 % within three laps of a safety car against 47.6 % real, now 43.6 %. All targets, frozen before scoring, were met, so it is **on** and
the simulator engine is version 3. The advice did not get better or worse: +0.001 points per decision, 52 of 928 answers changed; all seasons were already seen.
Also measured: stopping under a safety car with tyres older than five laps is clearly right in the replay (+3.22 points), with nearly new tyres
it gains nothing (−0.23, 90 % interval −0.76 to +0.29). No migration, no new models.

## Milestone 39

The replay that judges advice can now let the car react to a new safety car or VSC (`DecisionConfig.replan`, decision X12, evaluation only).
It agrees with real teams on 68.8 % of cars, against 63.3 % for "never stops". Judged with it, cheap safety-car stops for every plan gain
+0.084 points per decision (90 % interval +0.028 to +0.148) and +0.149 per lap through whole races, but the advice changed its mind 29 times against 26 in
2025 (limit 1.10 ×). One target missed, so they stay **off**. The rule against unclear extra stops was confirmed and stays on. Targets were frozen before
scoring; all seasons were already seen. Details: `docs/models/strategy_optimiser.md`. No migration, no new models, no version change.

## Milestone 38

Three faults of live mode are fixed (`docs/architecture/live_mode.md`, decision L9): a short database outage no longer
ends a run, waiting alerts are not lost, and messages with impossible values are refused and counted. Two planner
changes were built and scored on targets frozen before scoring (all seasons already seen); both missed and are **off**.
Cheap safety-car stops for every plan (`docs/models/strategy_optimiser.md`, X11) cost 0.058 points per decision in 2025.
Tyre freshness in overtaking (`docs/models/simulation.md`, S10) forecast passes better in all three seasons and met every
other target, but the advice changed its mind 92 times against 83 through whole races (limit 1.10 ×). No migration,
no new models, no version change.

## Milestone 37

The tyre-age correction of Milestone 35 was scored again, now with the rule against unclear extra stops
(`docs/models/simulation.md`). It missed its frozen targets: −0.043 points per decision over three seasons
(already seen), 90 % interval −0.076 to −0.012. It stays off. The loss still comes from extra stops, which the
planner is wrongly sure of; the rule only filters noise. The rule itself was scored through whole races
for the first time and met both limits in all three seasons: +0.023 points per lap and 83 changes of mind
against 95 (`docs/models/strategy_optimiser.md`). It stays on. No migration, no new models.

## Milestone 36

Simulated stops looked 2–3 s too slow in Milestone 35. The fault was in the measure, which counted rivals
that had just stopped themselves. Corrected, the mean error 10 and 20 laps after a stop is between −0.7
and +0.5 s in 2024–2025 (`docs/models/simulation.md`). So the simulator was not changed, and Milestone
35's figures are corrected; its verdict stands. A new rule stops the planner from adding a stop without
a clear gain (`docs/models/strategy_optimiser.md`, decision X10). It met its frozen target in all three
seasons (already seen), by little: +0.003 points per decision in 2025, +0.011 in 2026, +0.036 in 2024.
It is adopted for single-car advice. No migration.

## Milestone 35

The simulator counts a newly fitted set one lap too old. The correct count is built behind a setting
(`docs/models/simulation.md`, decision S9; no migration) and was scored on six targets frozen before
scoring (already seen; 2024 decides). Tyre ages, gaps after a stop, ghosts, undercut chances, speed and
unchanged numbers with the setting off were met. Replayed advice was missed: −0.107 points per decision
in 2024 and −0.087 in 2025, almost all from decisions where the corrected planner adds a stop. So it is
**not adopted** and stays off.

## Milestone 34

A ghost can follow a run: asked for in a replay, simulated feed or live run, it takes everything that
really happened up to the last lap and simulates only what its own stops change (`docs/models/ghost.md`,
decisions Q11 and Q12, migration 0022). On real races the finishing error falls while following in
all three seasons (2024: 2.39 → 1.93 → 1.73 places at the start, 10 and 20 laps later). On generated
races with a known answer the 80 % ranges held 85.4 %, just outside the 75–85 % set before scoring.
By the rule set then, following is **off** (`APEX_FOLLOW_GHOSTS`) and the dashboard has no controls
for it. It also
nearly doubles the wait for advice at true speed (typical 3.4 → 6.3 s for a car), so the speed targets
were missed too. All results are already seen.

## Milestone 33

The simulator closed the whole field up on the first safety-car lap; real fields take about four laps
(`docs/models/simulation.md`, decision S8; no migration). A gradual rule measured on 2023–2024 was
built and scored on seven targets frozen before scoring (already seen). Five held: gaps, other
undercuts, ghost finishes (2025 error 1.95 → 1.51 places), forecasts, and identical numbers with the
setting off. Two were missed: undercuts around a safety car (Brier 0.373 → 0.257, the cases' own rate
is 0.124) and advice as a safety car starts, judged in the old replay world (−0.114 points per
decision). All had to hold, so it is **not adopted** and stays off. Live ghosts are Milestone 34.

## Milestone 32

Ghost ranges and rival chances against real races (`docs/models/ghost.md`, decisions Q9–Q10; no
migration). Two corrections were fitted on 2024–2025 with targets frozen before 2026 was scored,
once. The finishing-range correction met its targets in the as-known-then world and is adopted there
(`finish_range` v1, registered from uncommitted code); it missed in hindsight. The rival-chance
correction missed and is not adopted. Every ghost now shows its record on 2024–2026. A stuck or dead
calculation no longer blocks later ghosts, and very large ghosts are refused.

- With Milestone 31's corrected comparison the reply-weighted undercut chance beats the cases' own
  rate in 2024 and 2025 (0.170 against 0.221, 0.169 against 0.227). Milestone 31's verdicts stay.

## Milestone 31

Advanced ghosts (`docs/models/ghost.md`, decisions Q5–Q8, migration 0021). A ghost can now place a
stop one to ten laps before or after a named rival's (the rival's reply weighted by the
rival-response model), bring a stop forward or add one if a safety car or VSC starts in a window,
change the teammate's stops and give a team order (cost an assumed 0.5 s), and choose rivals (real
stops or stop policy) and safety cars (real or drawn) separately. Up to four ghosts of one moment are
compared on the same simulated races with a robustness check. Replay's "what if" now runs on the
ghost code. Validation (already seen): nothing old changed; the reply-weighted undercut chance was
better than without the reply in both seasons, missed the cases' own rate in 2024 by 0.001 and met
it in 2025 (run once); comparisons repeat exactly and take about 7 s.

- After the results, the frozen undercut measure was found to compare the cars at the rival's real
  stop plus one lap, before the simulated rival had stopped in most advice-world races. The ghost's
  own rival figure had the same flaw and now compares the cars after both stops in each simulated
  race; the validation was not run again.

## Milestone 30

Ghost Simulation for stored races (`docs/models/ghost.md`, decisions Q1–Q4, migration 0020). A ghost
branches one car at the end of a lap with other stops and shows Reality, Baseline (its real stops,
simulated) and Ghost (the stops asked about) on the same random draws. `apex ghost`, `/ghosts` routes and
a dashboard page; scenarios and results are only ever added. Validation (already seen): 2024 met every
target; 2023 cannot be run (no earlier season to calibrate on); 2025, run once, missed the forecast
comparison and coverage, explained by Montreal and Barcelona; undercut calibration met in both seasons.
The Replay page's "what if" used its own code until Milestone 31.

## Milestone 29

The results of Milestones 12, 15, 16, 17 and 19 were run again with today's code, data and models
(`docs/models/results-refresh.md`, already seen). No target turned from met to missed. The team decision
now meets its speed target (6.3 s); advice on time costs −0.031 points per decision (limit −0.05, +0.003
before). The Milestone 17 check of later events had not been adapted to the advice history of Milestone 19;
given the same previous advice all 41 records match. The Docker image was rebuilt and started.

## Milestone 28

Built: the race state and lap features (version 7) keep the tyres a car has used, lap 1 included, and flag
a new compound without a stop as doubtful. The stop rows and race picture use them.

- **Fixed:** Monaco and Japan 2024 (tyres changed during a lap-1 red flag) now count the rule as met.
- **Left out:** Belgium 2025 and 2026 race 16, whose tyre data contradict themselves, and 11 other cars.
- **Not adopted:** terms for a car close behind another made the stop forecast slightly worse on 2023–2024,
  so 2025 and 2026 were not scored and the undercut alerts stay off.
- **Refitted afterwards** (2026-12-22, approved): `stop_policy` v3 on the corrected rows, now the default.
- **Corrected:** Milestone 27 said live advice handled Belgium correctly; it did not.

Details: `docs/models/close-racing.md`; decision N15 in the architecture.

## Milestone 27

Built: three corrections of the stop chances and separate terms for the first lap of a neutralisation
(`apex competitors stop-versions`). Rules frozen before running.

- **Not adopted:** every correction is at least 1.7 % worse on 2023–2024, so the milestone stopped at the
  choice. No final score, no alert retest, nothing changed.
- **Found:** most of the rival view's overconfidence in 2025 is faulty tyre data in Belgium and Miami, not
  the model. Elsewhere it is close to reality.
- **Open:** Belgium 2025 counts as a dry race in which another compound is still needed; the undercut
  alerts fail for another, unknown reason; the planner's version still expects too many stops in 2025.

Details: `docs/models/stop-forecast.md`; decision N14 in the architecture.

## Milestone 26

Built: tyre curves updated with the season's own races and a test of how well they predict the next
race's wear (`apex season wear`). Rules frozen before running.

- **Not adopted:** the best version has 0.3 % less wear error on 2023–2024 (0.5 % needed), so the
  milestone stopped at its first test. Advice was not tested, 2025 and 2026 were not looked at, and the
  planner is unchanged.
- **Learnt:** wear differs more between races than between seasons. Even all other races of the season
  would gain only 3 % in 2024 and nothing in 2023. This weakens the explanation given in Milestone 25.
- **Follow-up check:** practice long runs and the race's own first stints do not predict its wear better
  either (2023–2024). Work on the wear estimate stops here.

Details: `docs/models/season-wear.md`; decision N13 in the architecture.

## Milestone 25

Built: stint limits as a setting of the optimiser, limits learned from recent real stints, and a fairer
judging world for old tyres (`apex season limits`, `limits-verdict`). Rules frozen before running.

- **Not adopted:** every candidate lost to 20/42/55 on 2023–2024 (−0.16 to −0.20 points per decision;
  2024 alone −0.33 to −0.41). 2025 and 2026 were not scored again; the default is unchanged.
- **Learnt:** the soft limit guards against a wrong estimate of soft wear. Softs wore about 30 % faster
  than the planner expected in 2024 and half as fast in 2026. Updating soft wear during the season is
  the likely remedy, not tested.

Details: `docs/models/stint-limits.md`; decisions N11–N12 in the architecture.

## Milestone 24

Built: a measurement of neutralised stops against cars at the same moment, and generated races
with a known pit loss to judge it (`apex season stop-check`). Rules frozen before running it.

- **Not adopted:** error 5.6–6.1 s against 6.0 s for the present measurement, but more bias (−3.6
  to −4.6 s against −2.4 s). The rules needed both lower, so the milestone stopped: no model
  trained, 2025 and 2026 not scored, nothing registered.
- **Learnt:** both methods miss the known loss by about 6 s, so a lower error on real stops was no
  proof of a better measurement. The lap-number fault is not the main error.
- The 2026 advice losses under SC or VSC (−0.87 points per decision) were diagnosed afterwards:
  mostly the optimiser's stint limits, which forbid long soft stints teams now drive. Nothing is
  changed yet; see `docs/models/neutral-advice-diagnosis.md`.

Details: `docs/models/stop-measurement.md`; decisions N9–N10 in the architecture.

## Milestone 23

Built: an in-season update of the share of a green stop's loss that a neutralised stop costs
(`apex season share`), blended with the fitted share counted as 10, 30 or 100 stops. Rules frozen
before scoring; design on 2019–2022, only races with a neutralised stop counted.

- **Not chosen:** no variant passed; the best (`k` = 100) was 0.40 % better and better in 19 of
  45 races. No final score, nothing registered; pit-loss model and planner unchanged. 2023–2024,
  run for information, agree.
- **Found:** neutralised stops with implausible losses (Pérez, Suzuka 2023: 2,509 s; 42 others
  above 60 s or below −20 s). They inflate every mean error of neutralised stops.
- **Cause (checked after the milestone):** a stop is compared with the field on the same lap
  number, which under a safety car is another moment for cars far apart. Against cars at the same
  moment, the 2026 error on the same 122 stops falls from 10.1 to 7.0 s, and the 2026 safety-car
  share is 0.71, not 0.95. The diagnosis of Milestone 22 is weakened; the measurement is not
  changed yet.
- The 2026 loss under SC or VSC (−0.87 points per decision) stays open.

Details: `docs/models/neutral-share.md`; decisions N7–N8 in the architecture.

## Milestone 22

Built: a diagnosis of why the advice lost on 2026 races 12–23, pit-loss shares for a safety car
and a VSC (used by the simulator under a VSC), and a usual plan that meets the two-compound rule.
Rules frozen before scoring; 2026 races 12–23 had been seen in the diagnosis.

- **Cause:** a stop at the start of a safety car or VSC is assumed too cheap (0.73 of a green
  stop; 2026 safety car 0.95), and the usual plan could break the two-compound rule unpunished.
- **Not chosen:** split shares were 0.8 % better on 2023–2024 but better in only 6 of 40 races
  (31 tied); the frozen rule needs more than half. Pit-loss model and planner unchanged.
- **Missed:** 2026 pit-loss target (old model stays, 8.83 s); advice under SC or VSC on 2026
  (−0.87 points per decision; 2025 +1.45).
- **Changed yardstick:** advice against the fair usual plan on 2026 races 12–23 is −0.04 points
  (old) and +0.01 (adapted), against −0.11 and −0.07 before.
- The registry check of `booster.joblib` was done in the same days by another session (`1a573e6`).

Details: `docs/models/neutralised-stops.md`; decisions N4–N6 in the architecture.

## Milestone 21

Built: a season check that predicts each 2026 race from the races before it, compares the
unchanged models with four ways of adapting them, warns when a model drifts, and registers
what passes (`apex season models`, `strategy`, `drift`, `register`). Races 1–11 chose the ways;
the design was then frozen with a hash of the code, and races 12–23 were scored once.

- **2026 broke the data before the models.** Virtual safety cars, red flags and restarts are
  announced in new words, and 10 of 26 stops in Australia had the number of another lap. Fixed
  at the source, reported when they happen; lap features version 5.
- **Met:** every session loaded or its gap reported; no later race used; tyre and pace beat the
  simple models (tyre narrowly, 1.112 against 1.120 s).
- **Adapted and registered:** pace, safety car, start and practice wear (`pace` v4,
  `anomaly` v4, `safety_car` v2, `start` v2, `practice` v4). Response,
  overtaking and practice pace were worse adapted and keep their versions. The adapted planner was
  slightly better: forecasts 0.8 %, advice +0.05 points, both inside their intervals.
- **Missed:** advice against the circuit's usual plan, −0.07 points (races 1–11: +0.81); it
  loses at stops under safety car or VSC. 80 % ranges of the tyre model (72.9 %) and pit loss
  (61.4 %).
- **Drift:** warnings for 5 of 10 models after race 23. Pit loss is the worst: 11.1 s error
  against 4.3 s in 2025.
- Found on the way: when two track statuses tied, one was picked at random, so equal runs could
  differ (4 of 248 decisions). Older results may contain such picks; they were not run again.

Details: `docs/models/season-check.md`; decisions N1–N3 in the architecture.

## Correction: early tyre stints (2026-12-17)

OpenF1 dates 426 tyre stints in nine races one lap early, so APEX showed the new tyre before the
stop. Each is now dated from its out-lap, by one rule for stored history and live mode. OpenF1's
own values are kept, and corrected events are marked.

- All 350 sessions and all features were rebuilt; only the nine races changed. Live mode and
  stored history give the same race in all 70 races, without faults and with four kinds of fault.
- 86 stints fit no out-lap (15 in 2025-06, 20 in 2025-13, the others mostly in sprints). They
  stay as OpenF1 has them and are reported.
- Eight models were retrained with unchanged specifications; the old versions are kept.
- **The data are right now, but predictions are hardly better.** Error on 2025, same laps: tyre
  model 0.7995 to 0.7997 s, pace model 0.4002 to 0.4004 s. In cross-validation the tyre model
  is slightly worse (0.836 to 0.841 s), nearly all of it in Monaco 2024, where drivers saved
  their tyres and the wrong compounds happened to hide part of the model's error. Stop forecasts
  improve by 2 to 3 %.
- Undercut test and decision test on 2025 run again: the same results as before within 0.004
  Brier and 0.01 points, though 83 of 406 decisions differ. One more target is missed, by 0.04
  points: the uncorrected undercut chances are 10.04 points too high where they say 0.5 or above
  (limit 10). The corrected ones, which are used, meet every target.

Details: decision X9 in the architecture, `docs/data_dictionary/live.md` and the model cards.

## Milestone 20

Built: an API and a dashboard that show every run with its label, runs controlled from the
browser, one Docker image with an installation guide, and migration 0018.

Targets: labels, identical advice through API and command line (5 of 5 races), dashboard 2.6 s
behind the race, API answers 0.009 s, restarts and a new installation by the guide: met.
**Missed:** waiting for advice for one car in containers, 8.3 s instead of 5 s (95 %). Without
containers it is 7.0 s, also **missed**. A team in containers takes 10.0 s: met, narrowly.

Found and fixed on the way: a program killed during a calculation left a helper process behind
(Milestone 17); `--fault joined` of `apex live simulate` changed nothing (Milestone 18); a
simulation at true speed waited an hour before the start of the race.

Details: `docs/architecture/dashboard.md`, `docs/deployment.md`; decisions U1-U7 in the
architecture.

## Milestone 19

Built: advice calculated beside the running race, steadier advice, a status history for every
piece of advice, alerts, two `live` tables (migration 0017), `--team`, `--speed` and `--delay`
for `apex live simulate`, and `apex live alerts`, `evaluate-advice` and `evaluate-timing`.

2025 (SIMULATED feeds, models fitted on 2023–2024), design frozen first, run once:

- Holding on to advice gives 46 % fewer flips at a cost of 0.004 simulated points per decision
  (limit 0.05). A delay of 8 s costs nothing measurable.
- 95 % of advice arrives within 4.9 s for a car (limit 5) and 8.8 s for a team (limit 10). The
  slowest took 7.3 s and 17.0 s.
- Eleven 2025 races played twice gave the same advice and alerts; 0.3 alerts per lap and car.
- **Undercut alerts failed:** after one, the rival stopped 0.68 times as often as usual (target
  1.5 times). They are off by default.

Three older faults were found on the way and fixed: cars projected to the same time were put in a
random order (Milestone 17), stints dated one lap early by OpenF1 blocked all advice (Milestone
18), and the evaluation could not choose its cars in Miami 2025.

Details: `docs/architecture/live_strategy.md`; decisions V1–V8 in the architecture.

## Milestone 18

Built: the OpenF1 live connection, translation of live messages into the same events as the
history, a lap table that corrects itself, catch-up, feed health, recordings, a fault
simulator, two `live` tables (migration 0016) and `apex live run`, `simulate`, `status` and
`evaluate`.

Stored races sent as if live (SIMULATED), design frozen first, 2025 run once:

- Late, doubled and lost messages, a five-minute outage and a late start: the race picture is
  identical to the undisturbed one in all 24 races.
- **Records that OpenF1 never had: 506 of 511 reported; the target was all.** Nothing was made
  up.
- 99 % of messages are processed within 0.03 s (limit 1 s).

**No real live session has been followed yet.** That needs a paid OpenF1 account, planned
shortly before the 2027 season.

Details: `docs/architecture/live_mode.md`; decisions L1–L8 in the architecture.

## Milestone 17

Built: decisions at our own line crossing instead of after the last car, replay control,
recalculation between laps, recommendation records with all parts of CLAUDE.md §11, audit and
what-if, three `strategy` tables (migration 0015), `apex replay run`, `apex recommend show`,
`apex recommend audit` and `apex strategy timing-evaluate`.

2025, models fitted on 2023–2024, design frozen first, run once:

- Deciding on time against waiting for every car: +0.003 simulated points per decision (90 %
  interval −0.034 to 0.033; limit −0.05). Without recalculating between laps: −0.108.
- Four 2025 replays: all 156 records identical when replayed again and complete; 41 of 41
  checked are identical without later events.
- **Speed narrowly missed its limit at worst:** 5.3 s for a car (limit 5) and 10.2 s for a
  team (limit 10). Typical times are 2.9 s and 6–8 s.

The scoring was corrected on 2023–2024 before 2025 was run; the first version missed the limit
on 2023. Results of Milestones 13–16 were made with the full-field picture and are unchanged.

Details: `docs/models/recommendations.md`; decisions R1–R8 in the architecture.

## Milestone 16

Built: the cost of a double stop, the joint optimiser with a limit on what one car may lose,
championship standings, `strategy.team_evaluation` (migration 0014), `apex strategy team` and
`apex strategy team-evaluate`.

2025, models fitted on 2023–2024, design frozen first, run once:

- Joint against separate decisions: +0.04 simulated team points per decision (90 % interval
  0.02 to 0.07). It mostly keeps later stops apart; only 13 of 569 decisions change the
  next lap.
- Double-stop cost: 4.40 s error against 4.59 s with no extra loss, a narrow pass.
- **Speed missed its limit: 10.9 s against 10 s.** A faster simulator with
  identical results brought it to 8.3 s afterwards.

Details: `docs/models/team.md`; decisions T1–T6 in the architecture.

## Milestone 15

Built: penalties in the event history, traffic and battle rules, a forecast of rivals' next
stops, competitor profiles with facts, inferences and predictions kept apart,
`strategy.competitor_profile` (migration 0013), `apex competitors show` and
`apex competitors evaluate`.

2025, fitted on 2023–2024, design frozen first, run once:

- The stop forecast beats the average rate, the usual plan (6.3 against 7.6 laps off) and the
  most common tyre (63 % against 41 %). Its lead over the stop model alone is small and not
  certain. **Reliability missed its limit: 0.031 against 0.030.**
- In the optimiser it changed nothing, and in pit windows it did not hold up on 2025. Both
  keep their previous method.

The event history was rebuilt for all 350 sessions (generator version 2). The old one is in
`data/backups/live_events_generator_v1_2026-12-15.dump` (local, not in Git).

Details: `docs/models/competitors.md`; decisions C1–C6 in the architecture.

## Milestone 14

Built: the stop policy (`stop_policy` v1), cars that react to safety cars in the engine, the
pit-decision optimiser with sensitivity analysis, `strategy.strategy_evaluation`
(migration 0012), `apex models stop-policy`, `apex strategy optimise` and
`apex strategy evaluate`.

2025, models fitted on 2023–2024, design frozen first, run once:

- Every declared target met; the 80 % forecast (0.048 places worse than the running
  order, limit 0.05) and speed (4.5 s, limit 5 s) only narrowly.
- Optimiser against the circuit's usual plan: +1.56 simulated points per decision
  (90 % interval 0.96 to 2.16).
- Against the teams' real stops: +1.33, but that comes from three races where the replay
  is unrealistic. Without them: −0.10 (−0.38 to 0.18). **No advantage over the teams shown.**

Details: `docs/models/strategy_optimiser.md`; decisions X1–X7 in the architecture.

Data fixes made on the way changed the inputs of Milestones 12 and 13. Both were evaluated
again and their model cards corrected; `window_calibration` v2 replaces v1.

## Feature store: races without pit records (2026-12-15)

OpenF1 has no pit records for the first six races of 2023 and the sprint 2023-04-S; the
feature store reported that as "no stop". Feature set `lap` v3 infers the stops from the
out-lap flags, marks them (`pit_source`) and leaves unknowns empty (decision X8).

- 69 in-laps had passed as clean laps; 44 of them were in the tyre and pace training laps.
- `tyre` v3, `pace` v2 and `anomaly` v2 replace the earlier versions, which are kept.
- **Accuracy is unchanged.** 2025 MAE: tyre 0.7998 → 0.7995 s, pace 0.3995 → 0.4002 s.
- The stop and undercut models use the same data as before (recorded stops only).

## Soft-tyre limit checked again (2026-12-15)

The 2023–2024 decisions of Milestone 14 were scored again with the corrected stop counts, at
soft limits of 12, 20 and 30 laps. The order is unchanged and 20 laps stays. The gain over
the usual plan falls from +0.97 to +0.72 points per decision (0.36 to 1.10); the gain over
the teams' stops stays at +0.20 (0.02 to 0.39). On 2023 alone neither is clearly above zero.

## Open points

- **Miami 2025 is incomplete in our data:** laps 2–24 of 57 are missing from the OpenF1 file
  we downloaded; our import lost nothing. Downloaded again on 2026-12-16: identical, so the
  gap is at OpenF1. Jolpica has not been tried for these laps.
- **Tyre model switched to boosted trees** (`tyre` v5, approved 2026-12-17). With the corrected
  tyres they beat the linear model by 1.3 % in cross-validation; the rule set beforehand says to
  switch above 1 %. **On 2025 they are 2.4 % worse** (0.801 → 0.820 s), mostly from Japan. Neither
  difference is clear over races. Strategy does not use this model, so its results stay the same.
- 86 tyre stints with doubtful laps stay as OpenF1 has them, most of them in 2025-06 and 2025-13.
- The results of Milestones 12, 15, 16, 17 and 19 were measured again on 2026-12-22 (Milestone 29,
  `docs/models/results-refresh.md`). The slowest recommendation (5 s / 10 s) is not settled: two runs
  gave 6.1 s and 13.7 s for a team. Milestone 19's waiting times and Milestones 18 and 20 were not rerun.
- Advice on time now costs −0.031 points per decision (limit −0.05), a third of it from Montreal 2025.
- The stop forecast looked far too sure in 2025 when it expects a stop soon; mostly faulty tyre data in
  Belgium and Miami (Milestone 27). Belgium is left out of the stop rows since Milestone 28.
- The undercut alerts fail for a reason not yet found; a close-racing term did not help (Milestone 28).
- `stop_policy` v3 (2026-12-22) is fitted on the corrected stop rows of Milestone 28: cross-validation 0.1197 → 0.1174. It still predicts too many stops in 2025 (3.6 % of car-laps
  against 2.8 %). Version 2 also predicted too few on the first lap of a safety car; v3 did too (33 %
  against 54 % in 2025), and v4, loaded by default since Milestone 42, less so (37 %).
- `window_calibration` v3 belongs to a rejected experiment. v5 is the one to use and is
  loaded by default.
- The mid-race forecasts of 2023–2024 were run again with the corrected stop counts: average
  position error 2.32, 1.82, 1.55 and 1.16 at 20, 40, 60 and 80 % distance (running order:
  2.75, 2.25, 1.73, 1.18).
- **The replay world is unrealistic when the whole field stops under a late safety car**:
  rivals' stops stay fixed.
- The tyre curve flatters long soft stints; a stint limit guards against it.
- **Live advice for one car is slower than its target** (Milestone 43): 95 % within 5.6 s over three whole races, limit 5 s (Milestone 19: 4.9 s). Cause not examined.
- **Cheap safety-car stops look better than today's advice but are off** (Milestone 39): one of the limits, changes of mind in 2025, was missed by one change.
  Tested again in Milestone 43, they were too slow for live advice (6.4 s); quality was not scored again.
- **The planner stops under a safety car more often than teams do** (Milestone 39): 79.7 % against 47.6 % of cars. More than half of the
  extra stops are on tyres at most 5 laps old, where stopping gains nothing in the replay, and seems to cost points after the first laps (Milestone 40, a lead, not tested).
- **Simulated rivals on tyres 6–10 laps old still stop too rarely under a new safety car** (Milestone 42): 46.3 % against 78.8 % real,
  before 35.4 %. Those on nearly new tyres are now close (8.2 % against 5.7 %).
- **Cars on fresh tyres overtake too rarely in the simulator** (Milestone 38): 27.5 % against 35.5 % real in 2024. The
  correction is built but off.
- Pre-race intervals are still too narrow at 50 % (43.9 % in Milestone 29).
- Overcuts are not backtested; undercut windows add little to the gap alone.
- **2026 advice no longer beats the circuit's usual plan** (races 12–23), mainly at stops under
  safety car or VSC. Pit losses changed most in 2026 and their model was not adapted.
- `start` v1, `response` v1 and v2, `window_calibration` v1 to v5, `stop_policy` v1, v2 and v4,
  `tyre` v3 and v4, `pace` v2 to v4, `anomaly` v2 to v4, `overtake` v2, `practice` v3 and v4, `safety_car` v2 and `start` v2 were registered from uncommitted code (`-dirty` code version).

- **Montreal 2025 stop records** include pit-lane passes under the final safety car without a tyre
  change. The hindsight ghost replays them as stops (Milestone 30). Not fixed.
- **Ghosts after a late safety car where most cars stop** are unreliable in the hindsight world: the
  stops are costed too high and nobody can react (Barcelona 2025, error about 5.5 places). A cause was
  found in Milestone 33 (the field closes up too fast); the fix is built but off.
- **The ghost's undercut chances above 0.8 are too sure** (2024–2026: said 94 %, happened 59 %).
  Worst where the simulated gap hardly varies, typically around a safety car: said 99.8 %, happened
  19 % (32 cases). Partly because the field closes up too fast (Milestone 33). What is left is mostly
  a car stopping on the lap the safety car comes out and its rival one lap later: cause not known.
- Hindsight finishing ranges are too narrow late in a race (80 % range holds 67 % from 80 % distance).
- A team order's cost (0.5 s) is assumed, not measured.
- **The simulator ages a newly fitted set one lap too much:** after its out-lap it counts as two laps
  old, in the lap data and the tyre model's training as one (about 0.06 s per lap and simulated stop).
  Found in Milestone 34, affects every simulated stop. The fix is built but off (Milestone 35);
  scored again with the caution rule, it still loses points (Milestone 37).
- **The planner overrates extra stops** (Milestone 37): with the tyre age corrected it expects +0.21 from 48 of
  them, the replay gives −1.23. Cause not known.
- **The simulator misses two effects between cars** (Milestone 36): time lost in dirty air (0.42, 0.18 and
  0.08 s a lap within 1, 1–2 and 2–3 s of the car ahead) and time lost by the car that is passed; a pass
  even moves a car forward faster than its own pace. Neither moves the average cost of a stop.
- **Cars at the front gain too little after a stop, those behind too much** in the simulator (2024, 10 laps
  after: +2.6 s for places 1–5, −2.9 s for 11–15). Cause not known.
- Following ghosts slows the advice of the same run (Milestone 34); probably competition for the
  processor, not examined.
- Followed ghosts' 80 % ranges are slightly too wide on generated races (85.4 %; 84.5 % with the
  tyre age corrected, which is off).

## Resuming

```powershell
docker compose up -d --wait postgres
.\.venv\Scripts\alembic current
.\.venv\Scripts\pytest -q
```

`alembic current` should show `0022 (head)`.
