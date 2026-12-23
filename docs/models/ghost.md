# Ghost Simulation (Milestone 30)

A ghost replays one car of a stored race from the end of a chosen lap with other pit stops, and
shows three timelines side by side:

* **Reality** (HISTORICAL): what happened, from the stored laps and the result.
* **Baseline** (HYPOTHETICAL): the car's real stops after that lap, simulated.
* **Ghost** (HYPOTHETICAL): the stops asked about, simulated on the same random draws.

The effect of a plan is Ghost against Baseline, race by race, so luck cancels. Reality is shown to
judge the simulator, not the plan: what would have happened after another stop cannot be observed.
The plan this follows is [`0001-ghost-simulation-plan.md`](../briefs/0001-ghost-simulation-plan.md).

## How a ghost is made

1. **Branch point.** The race at the end of the chosen lap, read from the stored lap features
   exactly as live advice reads it (`snapshot_from_features`): positions, gaps, tyres, stops so
   far, track status. Wet races, red flags and laps outside 1 to the third-last are refused.
2. **World.** The rules for everything except the car asked about:
   * `hindsight` (default): rivals make their real stops, safety cars and VSCs come on their real
     laps, retirements happen on their real lap (the replay world of decision X5). Rivals do not
     react to the ghost.
   * `as_known_then`: the advice world. Rivals follow the stop policy; safety cars, VSCs and
     retirements are drawn; a planned stop within 10 laps is brought forward under a new safety
     car or VSC.
3. **Plans.** Baseline is the car's real stops after the branch lap; Ghost is the plan asked
   about. Both are simulated by the race simulator with the registered models, on the same
   random draws (same seed), so the difference between them is that of the plan.
4. **Checks.** A plan is refused when it cannot be driven: a car in the pit lane, more than three
   further stops, a non-dry tyre, a stop outside the laps left, stops out of order. It is
   simulated with a warning when it breaks the two-compound rule (the car would be disqualified;
   the simulation does not do that), when the car's tyre history is doubtful, or when a set
   would be older than the tyre model is trusted for (20 laps soft, 42 medium, 55 hard,
   counted from the tyre's first lap, qualifying laps included). A race where more than half
   the field stopped under one safety car or VSC is flagged in the hindsight world.
5. **Storage.** Scenarios (`strategy.ghost_scenario`) and results (`strategy.ghost_result`) are
   only ever added. A revision or a copy is a new scenario naming its parent. Calculating again
   adds a result. The race data are only read.

**Trace.** The simulator can now keep each car's stops, tyre age and compound at every lap's end
(`simulate(..., trace=True)`). Without the trace every number is as before, so the engine
version stays 2: existing stored runs and their reproducibility hashes are unaffected.

## Using it

* Command line: `apex ghost branch --event 2024-01 --lap 20` lists the cars at that moment;
  `apex ghost create --event 2024-01 --lap 20 --driver leclerc --plan 21:hard --calculate`
  stores and simulates a ghost; `list`, `show`, `calculate`, `revise` and `copy` follow.
* API: `GET /races/{event}/laps/{lap}`, `GET /ghosts`, `POST /ghosts`, `GET /ghosts/{id}`,
  `POST /ghosts/{id}/calculate`, `POST /ghosts/{id}/revisions`, `POST /ghosts/{id}/copy`. Every
  ghost answer is labelled hypothetical. Calculations run in a worker process of their own.
* Dashboard: the **Ghost** page. Choose a race, a lap, a car and stops. It shows Reality,
  Baseline and Ghost finishes, the places and points gained with their range, a position chart of
  the three timelines (10–90 % shading), how closely the baseline followed reality in this race,
  and the warnings and assumptions.
* Since Milestone 31: `--plan` defaults to `real` (the car's real stops). `create` and `revise`
  take `--rival D --move undercut|overcut --rival-laps N [--rival-tyre T]`,
  `--sc-window 20-30 --sc-tyre T [--sc-extra]`, `--mate-plan P|real` and
  `--team-order LAP [--order-for-mate]`; `--world` also takes `rivals_react` and
  `drawn_neutralisations`. `apex ghost compare ID ID [ID ID] [--no-robustness] [--json]` compares
  stored ghosts. The API takes `rival`, `safety_car` and `team` objects in `POST /ghosts` and
  revisions, and `POST /ghosts/compare` with `scenario_ids` (2 to 4). The Ghost page has the same
  choices, the rivals and safety-car settings as two choices, and a comparison in the stored
  ghosts tab.

## Limits

* **Nobody can observe what another stop would have done.** The effect is a simulation; reality
  only tests the baseline.
* **Rivals don't react in the hindsight world.** Where most of the field stopped under a late
  safety car (Montreal, Barcelona, Imola 2025), a ghost that stays out looks far too good. Such
  races are flagged on the result.
* **Rivals over-react in the as-known-then world:** stop policy v3 predicts too many stops.
* **Laps, not moments.** The simulator works lap by lap, so passes within a lap and exact pit-exit
  traffic are estimates.
* **Tyre curves** flatter long soft stints. Very old sets are flagged, not refused.
* **Not observed:** fuel loads, engine modes, tyre sets left and damage. They are covered by the
  pace and wear uncertainty, not modelled. Every compound is assumed available, new.
* **Driver instructions** (push, save tyres, let a team-mate by) are not simulated.
* **The car asked about retires where it really did,** whatever its plan, in the hindsight world.
* **More than three real stops after the branch** cannot be followed; such ghosts are refused.

## Validation targets (frozen 2026-12-22, before any run)

Written before the validation script was run, and not loosened afterwards. After they were
written, the script was tried once on Bahrain 2024 to check that it works. 2023–2024 are the
design seasons; 2025 is run once with the same targets. **Every season has been scored before
by other milestones, so all results here are "already seen".**

**Setting.** Dry races of 2023–2024. Branch at the end of the lap nearest 20, 40, 60 and 80 % of
the race. One ghost per race and distance, centred on the leader, 1,000 simulated races, seed 7.
The leader is not scored; every other car that is running at the branch and is classified at
the end is scored. Retired cars are left out because the hindsight world retires them on their
real lap, which would make them right by construction.

Two worlds are run on the same cars:

* **hindsight** (the ghost's default): rivals make their real stops; real safety cars, VSCs and
  retirements.
* **as known then** (the advice world): every scored car follows the stop policy; safety cars,
  VSCs and retirements are drawn. This is the existing mid-race forecast of the strategy
  optimiser, run here on the same cars, so the two compare directly.

**Measures.** The position error is the absolute difference between a car's average simulated
finishing position and its real one. Coverage uses central intervals of the randomised
probability integral transform, as in [`simulation.md`](simulation.md).

| # | Target |
|---|---|
| G-T1 | In 2023–2024, the hindsight baseline's position error is lower than the as-known-then forecast's at each of 20, 40, 60 and 80 % |
| G-T2 | In 2023–2024, the hindsight baseline's position error is below 2.32, 1.82, 1.55 and 1.16 places at 20, 40, 60 and 80 % (the numbers in the plan; see the note below) |
| G-T3 | In 2023–2024, pooled over the four distances, the hindsight baseline's 50 % and 80 % intervals hold the real finishing position 45–55 % and 75–85 % of the time |
| G-T4 | Real undercuts of 2023–2024: the Brier score of the ghost's chance that the car that stopped first is ahead once both have stopped is below 0.20 and below that of the cases' own average rate |
| G-T5 | Determinism: the same ghost run twice gives identical numbers |
| G-T6 | Isolation: the lap feature files are byte for byte the same before and after the runs |

**Note on G-T2.** The plan quotes 2.32 / 1.82 / 1.55 / 1.16 places as the existing forecast
error. When the targets were written their source was not found; it is the 2023–2024 mid-race
forecast run again with corrected stop counts (`PROGRESS.md`, open points). Which cars it scored is
not recorded there, so G-T1, which compares the same cars in the same run, is the fairer
comparison. G-T2 is kept as written.

**Real undercuts (G-T4).** A case is a car that stopped at the end of lap L while the car directly
ahead of it at the end of lap L − 1 stayed out and stopped on a later lap M, at most 15 laps
later. The ghost branches at the end of lap L − 1 with the car's real stops (the baseline) in the
hindsight world, so both cars stop on their real laps. The outcome is whether the car is ahead of
that rival at the end of lap M + 1. Cases where either car is not running then are left out.

## Results (run 2026-12-22, already seen)

Script `data/reports/m30/ghost_validation.py`, scored by `data/reports/m30/score.py`; results in
`data/reports/m30/design_2023_2024.scored.json` and `check_2025.scored.json`.

**2023 could not be run.** Every 2023 race was refused because the models are calibrated on an
earlier season and APEX has none before 2023. The design results are therefore **2024 alone**
(23 races, 1,474 car-branches; 9 branches skipped for wet tyres). This was not foreseen when the
targets were written.

**Finishing position error (places), hindsight baseline against the as-known-then forecast on
the same cars.** Difference: hindsight − forecast, 90 % interval resampling whole races.

| Distance | 2024 hindsight | 2024 forecast | 2024 difference | 2025 hindsight | 2025 forecast | 2025 difference |
|---|---|---|---|---|---|---|
| 20 % | **1.58** | 2.20 | −0.62 (−0.71 to −0.51) | 2.35 | **2.33** | +0.02 (−0.43 to 0.58) |
| 40 % | **1.21** | 1.72 | −0.51 (−0.62 to −0.41) | 2.08 | **1.96** | +0.12 (−0.35 to 0.74) |
| 60 % | **1.12** | 1.44 | −0.32 (−0.39 to −0.25) | 1.83 | **1.69** | +0.14 (−0.30 to 0.71) |
| 80 % | **0.84** | 1.06 | −0.22 (−0.33 to −0.14) | 1.57 | **1.32** | +0.25 (−0.17 to 0.80) |

Position error at the ends of later laps (median simulated position against the real order),
hindsight / forecast: 2024 1.26 / 1.85, 0.93 / 1.33, 0.74 / 1.08, 0.41 / 0.46; 2025 1.52 / 2.06,
1.28 / 1.63, 1.00 / 1.12, 0.85 / 0.64.

**Coverage of the real finishing position** (pooled over distances): hindsight 50 % interval
52.1 % in 2024 and 45.4 % in 2025; 80 % interval 79.1 % and 69.7 %. The forecast's were 60.4 %
and 86.9 % in 2024, 55.2 % and 83.0 % in 2025 (too wide).

**Real undercuts.** 297 cases in 2024 (35 skipped), 238 in 2025 (16 skipped). The car that stopped
first was really ahead once both had stopped in 33 % of the 2024 cases.

| | 2024 | 2025 |
|---|---|---|
| Brier score of the ghost | **0.144** (0.123 to 0.169) | **0.168** (0.139 to 0.201) |
| Brier score of the cases' own rate | 0.221 | 0.227 |
| Cases given 0.8–1.0 / really ahead | 31 / 71 % (said 93 %) | 52 / 71 % (said 92 %) |

The ghost is well calibrated below 0.8 and too sure above it in both seasons.

| Target | 2024 | 2025 (run once) |
|---|---|---|
| G-T1 beats the forecast at every distance | **Met** | **Missed** at all four (differences not clear: every interval includes 0) |
| G-T2 below 2.32 / 1.82 / 1.55 / 1.16 | **Met** | **Missed** (2.35, 2.08, 1.83, 1.57) |
| G-T3 coverage 45–55 % and 75–85 % | **Met** (52.1 %, 79.1 %) | **Missed** (45.4 %, 69.7 %) |
| G-T4 undercut Brier below 0.20 and the rate | **Met** (0.144) | **Met** (0.168) |
| G-T5 determinism | **Met** (3 of 3 races) | **Met** on the 2 races run; the third sample race was wet and not run, which the score script counts as a miss |
| G-T6 feature files unchanged | **Met** (406 files) | **Met** (210 files) |

**Why 2025 misses.** Two races explain it. Without Montreal (2025-10) and Barcelona (2025-09) the
hindsight world is 0.30 places better than the forecast in 2025, as it is in 2024 (this is after
the results were seen and changes no verdict):

* **Montreal 2025 (data fault).** The stop records include pit-lane passes under the final safety
  car without a tyre change (stop count up, same compound, tyre age still rising). The hindsight
  world replays them as stops, so most of the field drops 10 places or more that it never lost:
  error 7.5 places at every distance.
* **Barcelona 2025 (model limit).** Most of the field really stopped under the lap-54 safety car.
  The simulator charges those stops too much: stoppers fall 5–10 places and cars that stayed out
  gain them, where in reality fresh tyres won the places back after the restart. This is the
  known weakness of neutralised stops (decisions N4–N10). Error 5.3–6.0 places.

Montreal's ghosts carry the crowded-neutralisation note; Barcelona's do not, because its stops
were spread over laps 54 to 56 and no single lap had half the field (the note's rule). Neither cause was fixed in this
milestone: a fix would change the hindsight world after its results were seen.


## Milestone 31: advanced ghosts

### What it adds

* **Against a named rival.** The car's next stop goes a number of laps (1 to 10) before
  (undercut) or after (overcut) the rival's next stop: its real one where rivals make their real
  stops, otherwise the lap on which it most often stops in Baseline (same seed). The result
  gives the chance of being ahead of the rival once both have stopped and at the flag, against
  Baseline's. For an undercut of two laps or more, the rival may answer by stopping on the next
  lap: P(cover) comes from the registered rival-response model (`response` v2,
  [`pit_windows.md`](pit_windows.md)) and weighs the two outcomes, as the pit-window module
  does. One lap before, covering is the rival's own stop, so nothing is weighed; overcuts are
  not weighed either (the rival stops first).
* **Stops that depend on a safety car.** "If a safety car or VSC starts between laps a and b,
  stop for X": either the next planned stop is made then, or an extra stop is made. The rule
  fires once, on the first lap in the window neutralised by a safety car or VSC that started
  during the simulation. It is a per-car option of the simulator (`NeutralRule`); a car without
  one is simulated exactly as before, so the engine version stays 2. The result says how often
  it fired.
* **Team.** The teammate's stops can change too; teammates stopping on the same lap lose what is
  missing of the measured separation between pit exits (Milestone 16). An optional team order
  (`TeamOrder`): from lap N, on the first green lap the car letting the other by is directly
  ahead by at most 1.0 s, the two swap and the one letting by loses **an assumed 0.5 s**. No data
  measure what a team order costs; the result states the assumption.
* **Rivals and safety cars as separate settings.** Rivals make their real stops or follow the
  stop policy; safety cars, VSCs and retirements are the real ones or drawn. `hindsight` and
  `as_known_then` are two of the four combinations; `rivals_react` (policy rivals, real safety
  cars) and `drawn_neutralisations` (real rival stops, drawn safety cars) are new.
* **Comparison.** Two to four stored ghosts of the same race, lap, car, world, iterations and
  seed, on the same simulated races: ranked by the car's expected points, with the share of races
  in which each gives the best place and the chance each finishes ahead of each other one.
  **Robust** means none of the optimiser's changed assumptions (pit loss ±10 %, tyre wear
  ±25 %, the car's pace ± one standard deviation, overtaking harder or easier, and no further or
  twice as many safety cars when they are drawn) makes another plan better by more than two
  standard errors (300 simulated races each). Comparisons are not stored.
* **Replay what-if.** The Replay page's "what if" now runs on the ghost code from the run's own
  race state: Baseline is the recommended plan (nothing after the moment is read), the plan is
  checked as a ghost's, and the answer adds the effect against the recommended plan in the same
  simulated races. The answer keeps the run's label and is marked hypothetical.

Format 2 scenarios store these in `strategy.ghost_scenario.interventions` (migration 0021).
Interventions enter the fingerprint only when there are any, so the format 1 scenarios stored in
Milestone 30 keep theirs.

### Validation targets (frozen 2026-12-23, before the runs below)

Written before the validation script was run and not loosened afterwards. **2024 and 2025 have
been scored before, so every result is "already seen".** Two checks were already run while the
code was built, before these targets were written, and are reported as such: the four stored
Milestone 30 ghosts were recalculated (M-T1 b), and the new simulator tests were run (M-T3, M-T4).

| # | Target |
|---|---|
| M-T1 | Nothing old changes: (a) every earlier simulation and ghost test passes unchanged; (b) the four ghosts stored in Milestone 30 are recalculated with identical timelines, effect, calibration and reality; (c) a Bahrain 2024 ghost in the `as_known_then` world gives identical numbers with the Milestone 30 code (commit `0f628a7`) and the new code |
| M-T2 | Real undercuts of 2024 in the advice world: the Brier score of the response-weighted chance is below that of the cases' own rate, and not more than 0.005 above that of the same chance without the reply. 2025 is run once with the same targets |
| M-T3 | Safety-car rule: fires on the first new neutralisation inside its window, never outside it, once; with drawn one-lap neutralisations its firing share is within four standard errors of the exact chance (unit tests) |
| M-T4 | Team: the double-stack loss only when both cars stop on the same lap; a team order swaps the cars only when its conditions hold, and the car letting by is at least the assumed cost behind (unit tests) |
| M-T5 | A plan in a comparison gives exactly the numbers of its own ghost; the same comparison run twice is identical |
| M-T6 | Four plans at 1,000 simulated races, with the robustness runs, in under 10 s on this machine (race already loaded) on each of Bahrain, Monza and Abu Dhabi 2024 |
| M-T7 | Every new answer is labelled hypothetical; Replay's what-if keeps the run's label; the page is checked in the browser, also from a rebuilt Docker image |

**Real undercuts (M-T2).** The cases of G-T4: a car that stopped at the end of lap L while the car
directly ahead at the end of lap L − 1 stayed out and stopped on a later lap M, at most 15 laps
later. The ghost branches at the end of lap L − 1 in the `as_known_then` world, with the car's
real stops; the rival follows the stop policy. The chance without the reply is P(the car is ahead
of the rival at the end of lap M + 1). The cover runs the same with the rival stopping at the end
of lap L + 1 (its next stop moved there), measured at the same lap; P(cover) is the response
model's at lap L. The weighted chance is P(cover) × covered + (1 − P(cover)) × not covered. The
ghost makes the real stop L rather than a stop placed against the rival's predicted lap, because
only the real stop has a known outcome; this tests the reply weighting, not the placing of the stop.
Cases where either car is not running at the end of lap M + 1 in most simulated races are left
out. 1,000 simulated races, seed 7.

### Results (run 2026-12-23, already seen)

Scripts in `data/reports/m31/`: `same_as_m30.py` and `one_ghost.py` (M-T1), `undercut_reply.py`
scored by `score_undercut.py` (M-T2), `compare_check.py` (M-T5, M-T6); results beside them.

**Real undercuts in the advice world (M-T2).** 297 cases in 2024 (35 skipped), 238 in 2025
(16 skipped), the same cases as G-T4. 90 % intervals resample whole races.

| | 2024 | 2025 (run once) |
|---|---|---|
| Car really ahead once both had stopped | 33.0 % | 34.9 % |
| Mean chance given, with the reply / without | 11.3 % / 10.3 % | 17.1 % / 16.0 % |
| Mean P(cover) from the response model | 0.32 | 0.34 |
| Brier score, reply-weighted | 0.2221 (0.185 to 0.254) | **0.2034** (0.168 to 0.240) |
| Brier score, without the reply | 0.2292 (0.191 to 0.262) | 0.2117 (0.174 to 0.251) |
| Brier score of the cases' own rate | **0.2211** | 0.2271 |
| Weighted minus without the reply | −0.0071 (−0.011 to −0.003) | −0.0082 (−0.015 to −0.002) |
| Cases two laps or more apart: weighted / without | 0.248 / 0.256 (211) | 0.222 / 0.228 (165) |

Weighing the reply makes the chance better in both seasons, by a small and clear amount. In 2024
the weighted chance is still not better than the cases' own rate (by 0.001); in 2025 it is.

**Why the advice world gives such low chances (found after the results; no verdict changes).**
The frozen measure compares the two cars at the end of lap M + 1, the rival's *real* stop plus
one. In the advice world the rival's stop is drawn from the stop policy, and in many simulated
races it has not stopped by then, so it leads without having paid its stop. At Bahrain 2024 the
rival had stopped by lap M + 1 in only 34 % of the simulated races; counting only those, the
chance rises from 7 % to 21 % (the real rate there is 36 %). The measure tests the reply weighting
fairly (both chances share it) but understates the undercut itself.

The same flaw was in the ghost's own rival figure, which compared the cars at a fixed lap after
the rival's most common stop. **It was corrected after these results**: the ghost now compares the
cars in each simulated race at the end of the lap after the later of their two next stops (the
flag if either makes none) and says how often the rival stops. With real rival stops nothing
changes. M-T2 was not run again with the correction, so its verdicts stand as measured.

**Speed (M-T6).** Four plans at 1,000 simulated races with the robustness runs (two runs each,
race already loaded): Bahrain 7.12 / 7.34 s, Monza 6.60 / 6.63 s, Abu Dhabi 7.03 / 7.34 s. A first
measurement, made while the 2024 undercut runs were using the processor, gave 9.47 / 9.35,
8.14 / 8.50 and 8.68 / 10.56 s; it was repeated once with nothing else running.

| Target | Result |
|---|---|
| M-T1 nothing old changes | **Met**: the full suite passes (1,186 passed, 7 skipped; the only edits to earlier tests are the migration head, the what-if plan test now using the ghost's check, and the API test's stand-in desk taking the new `create` arguments, its assertions unchanged); the four stored Milestone 30 ghosts give identical timelines, effect, calibration and reality (run while building); two Bahrain 2024 `as_known_then` ghosts are identical with the Milestone 30 code |
| M-T2 reply-weighted undercut chance, 2024 | **Missed**: Brier 0.2221 against the rate's 0.2211; not worse than without the reply (−0.0071): met |
| M-T2 reply-weighted undercut chance, 2025 (run once) | **Met**: Brier 0.2034 against the rate's 0.2271 and 0.2117 without the reply |
| M-T3 safety-car rule | **Met** (unit tests, run while building: window, first new neutralisation, once; firing share within four standard errors of the exact chance over 20,000 races) |
| M-T4 team | **Met** (unit tests: shared pit box only on the same lap; team order only under its conditions, at least the assumed cost) |
| M-T5 comparison | **Met** on Bahrain, Monza and Abu Dhabi 2024: each plan's numbers identical to its own ghost's; two runs identical |
| M-T6 speed | **Met** with nothing else running (at most 7.34 s); see above for the first measurement |
| M-T7 labels and pages | **Met**: every new API answer labelled hypothetical; Replay's what-if keeps REPLAY and is hypothetical (API test); the page checked in the browser locally and from a rebuilt Docker image (a team and safety-car ghost through the container's API, and its page) |

**Seen while checking.** At Abu Dhabi 2024 the comparison was not robust: a lower pit loss or
twice as many safety cars would favour another plan. A rule that brings a stop forward under a
safety car can lose points (Abu Dhabi 2024, Sainz: 17.99 against 18.21), which fits the known
overcosting of stops under a neutralisation; the result carries a warning.

## Milestone 32: how far the numbers can be trusted

### Cases and causes (2024 and 2025 only, already seen)

Scripts in `data/reports/m32/`: `collect.py` (cases), `diagnose.py`, `late_errors.py`,
`correct.py`. Cases as in Milestone 30: finishes from 20, 40, 60 and 80 % distance in all four
worlds (1,474 car-branches in 2024, 1,443 in 2025) and real undercuts (297 and 238).

**The undercut check with the corrected comparison** (both cars have stopped in each simulated
race; Milestone 31's verdicts stay as they were measured). Advice world, reply weighted:

| | 2024 | 2025 |
|---|---|---|
| Brier score, reply-weighted | 0.1696 | 0.1689 |
| Brier score, without the reply | 0.1790 | 0.1786 |
| Brier score of the cases' own rate | 0.2211 | 0.2271 |
| Weighted minus without (90 % interval over races) | −0.0094 (−0.0171 to −0.0027) | −0.0097 (−0.0197 to 0.0004) |
| Mean chance given / really ahead | 27 % / 33 % | 33 % / 35 % |

**Finishing ranges.** Early ranges are too wide in 2024 and late ones too narrow in both seasons.
The sure but wrong late cases are mostly events outside the simulator: penalties added after the
flag (Alonso, Melbourne 2024), a disqualification that moves every car behind up (Russell, Spa
2024) and late crashes (Norris, Austria 2024). At 80 % distance in 2024 the 80 % range holds 72 %
of the classified finishes but 80 % of the places at the start of the last lap; in 2025 (without
Montreal) 66 % and 76 %, so there it is only part of the cause.

**Undercut chances above 80 %.** Two causes were seen, both in the simulator and not changed here:
the gap between two cars under a safety car is simulated with almost no spread (0.0 to 0.5 s), and
in 2025 the gain of stopping four or more laps earlier was too large (by about 2 s in the median).

### Targets (frozen 2026-12-23, before any ghost was scored on 2026)

2026 is run once. No ghost had been scored on it: single ghosts of its last race were stored in
Milestones 30 and 31 without a comparison over cases. Other milestones had used the season, so it is
new for ghosts and not fully unseen. Both corrections are fixed in `correct.py` with the
coefficients of `frozen_coefficients.json`, fitted on 2024 and 2025 without Montreal 2025, whose
stop records are faulty. They are judged for each world separately (`hindsight` and
`as_known_then`; the other two worlds get no correction).

* **Range:** the simulated distribution is raised to a power (sharper or flatter) and mixed with a
  blurred copy of itself (events outside the simulator); both depend on the share of the race left.
* **Rival chance:** a logistic correction whose slope depends on the laps between the two stops.

| # | Target |
|---|---|
| U1 | Corrected rival chance: lower Brier score than uncorrected fitted on 2024 and tested on 2025, the reverse, and on 2026 |
| U2 | On 2026, corrected chances of 80 % or more come true within 10 points of what was said ("too few" under 20 cases) |
| U3 | On 2026, the corrected 80 % range holds 75–85 % overall and 70–90 % at each distance, the 50 % range 45–55 % overall |
| U4 | On 2026, the corrected ranges' ranked probability score is not higher than the uncorrected |
| U5 | With corrections off, every earlier number is identical |
| U6 | After a forced timeout and a forced crash the next ghost works; the largest allowed request stays within the memory limit |

The rival correction is adopted in a world only if it meets U1 and U2, the range correction only if
it meets U3 and U4. **Already known when frozen:** the rival correction fails U1 in both worlds
(hindsight, 2025 to 2024: 0.144 to 0.156; as known then: worse in both directions), so it will not be
adopted; its 2026 score is reported for information. The range correction lowered the ranked
probability score both ways in `as_known_then` (−0.025 and −0.037) and gave −0.005 and +0.003 in
`hindsight`.

### Results (2026 run once, 2026-12-23)

23 races, 1,518 car-branches (1 branch skipped) and 313 real undercuts (17 skipped).

| 2026 | hindsight, uncorrected | hindsight, corrected | as known then, uncorrected | as known then, corrected |
|---|---|---|---|---|
| Real finish inside the 50 % range | 42.4 % | 45.2 % | 52.5 % | 46.0 % |
| Inside the 80 % range | 67.6 % | 73.4 % | 80.8 % | 76.1 % |
| – from 20 / 40 / 60 / 80 % distance | 74 / 68 / 64 / 65 % | 75 / 73 / 72 / 74 % | 87 / 84 / 80 / 73 % | 78 / 77 / 75 / 74 % |
| Ranked probability score | 1.1637 | 1.1437 | 1.1196 | 1.1071 |
| Corrected minus uncorrected (90 % interval) | | −0.0200 (−0.0406 to −0.0048) | | −0.0124 (−0.0258 to 0.0017) |
| Undercut Brier score (rate: 0.1664) | 0.1829 | 0.1765 | 0.1322 | 0.1365 |
| Chances of 80 % or more: said / happened | 95 % / 44 % (57) | 93 % / 26 % (38) | 89 % / 14 % (7) | 87 % / 33 % (9) |

| Target | hindsight | as known then |
|---|---|---|
| U1 rival correction better in all three tests | **Missed** (2025 to 2024: 0.144 to 0.156) | **Missed** (worse in all three) |
| U2 corrected chances of 80 % or more within 10 points | **Missed** (93 % said, 26 % happened) | Too few cases (9) |
| U3 corrected ranges | **Missed** (80 % range holds 73.4 %) | **Met** (76.1 %; 74–78 % by distance; 50 % range 46.0 %) |
| U4 ranked probability score not higher | **Met** (−0.0200) | **Met** (−0.0124) |

| Target | Result |
|---|---|
| U5 nothing else changes | **Met**: the stored ghosts and two Bahrain 2024 ghosts of the Milestone 31 code give identical simulated numbers; the only differences come from the version number, texts, and Milestone 31's own correction of the rival comparison |
| U6 runtime | **Met**: after a forced timeout and a killed worker the next request was answered; the largest ghost allowed for Bahrain (10,100 simulated races) needed 1,320 MB of the 1,500 MB limit and 19 s |

**What is adopted.** The range correction for `as_known_then` only (`finish_range` v1). There it
trades some overall coverage (80.8 to 76.1 %) for ranges equally honest at every distance and a
better score, which on 2026 alone is not clear (the interval includes 0). It is shown beside the
simulated range; no simulated number is replaced. The rival correction is not adopted.

**Gaps that hardly vary (found after the 2026 results; changes no verdict).** Of the 140 real
undercuts given 80 % or more in `hindsight` over three seasons, 32 had a simulated gap that was
almost the same in every race (spread below 1 s), typically around a safety car. They were given
99.8 % and came true 18.8 % of the time. The other 108 were given 92 % and came true 71 %. The
simulator seems to charge a stop under a safety car too much, so the car that stopped just before
it looks safely ahead. The fault is in the simulator and was not changed; the ghost now warns.

### What every ghost shows now

* **Its record**, whatever was adopted: how often the real finish was inside the 80 % range from
  about that distance, and how often a car was really ahead when ghosts gave about that chance
  (2024–2026, uncorrected; `src/apex/ghost/track_record.json`, built by
  `data/reports/m32/track_record.py`). Where rivals make their real stops, the record is that of
  the chance if the rival keeps its stop. Overcuts and the two mixed worlds' rival chances have not
  been checked, and the ghost says so. The gain over the baseline cannot be checked against reality.
* **A warning** when a high chance rests on a gap that hardly varies.
* **Runtime limits:** a job is stopped after 180 s and the worker restarted; a dead worker is
  replaced; a ghost needing more than 1,500 MB is refused with the number of races that fits.

| Chance given (hindsight, rival keeps its stop) | Cases | Said | Really ahead |
|---|---|---|---|
| 0–20 % | 383 | 4 % | 5 % |
| 20–40 % | 125 | 29 % | 22 % |
| 40–60 % | 103 | 49 % | 51 % |
| 60–80 % | 97 | 70 % | 67 % |
| 80–100 % | 140 | 94 % | 59 % |

**Limits.** The undercut cases are stops teams chose to make, and only those where the rival
stopped within 15 laps. The finishing record leaves out retired cars and each race's leader at the
branch. The scripts that collect the cases and fit the correction are kept locally with the other
validation scripts, not in the repository.

## Milestone 34: ghosts that follow a race

**Built, off by default.** The ranges missed their frozen target (L2 below), and the rule set before
scoring was that following then stays off. It also makes the advice slower (L5). `APEX_FOLLOW_GHOSTS=true` switches it on for runs, the API and
the command line. The dashboard keeps the one-time what-if on the Replay page and has no controls
for followed ghosts.

### How it works

1. A ghost is asked for in a run (replay, simulated feed or live): a car and its stops from now on.
   It starts from the car's real place and tyres at that moment.
2. When the car completes a lap, everything that really happened up to then is taken as it was:
   rivals' laps and stops, safety cars, retirements. The ghost gets the real car's lap plus the
   simulated difference between its own lap and the real car's (own tyres, own traffic, same random
   draws). Where the real car stopped and the ghost did not, its lap is simulated and placed among
   the rivals' real times instead, so that a slow real stop is not charged to the ghost.
3. From there to the flag the race is forecast as in `as_known_then`. The **Baseline** is what the
   car really did so far, followed by the plan advised to it, or else the best plan APEX finds
   (used again for up to 5 laps).
4. Each update is stored with the lap and race time it knew. A ghost ends with a reason: red flag,
   wet-weather tyres, retirement, the flag, playback moved, asked to end, end of the run. While the
   data are doubtful it waits and says why.

At most three ghosts per run, in a process of their own; a slow calculation skips to the newest lap.
Rivals do not react to the ghost on laps already run. A ghost that made the car's own stops is the
real car, used tyre sets included; any other ghost gets new sets.

**Using it (switched on).** `apex replay run|live run|live simulate ... --ghost leclerc@20=now:hard`,
or for a run going on `apex ghost follow --run ID --driver D --plan now:hard`,
`apex ghost followed --run ID`, `apex ghost end --run ID FOLLOW_ID`. API: `GET` and `POST
/runs/{id}/ghosts`, `DELETE /runs/{id}/ghosts/{follow_id}`. Such a request can only start or end a
ghost; it cannot control the run.

### Targets (frozen 2026-12-23, before any scoring) and results (already-seen seasons)

L2 uses generated 2024 races in which the car's other race is known; L3 real dry races from 20 % and
40 % distance, cars in places 2, 5, 8, 11, 14 and 17 that finished. 2024 decided; 2025 and 2026 were
then scored with the same targets. 1,000 simulated races each.

| Target | Result |
|---|---|
| L1 a ghost with the real car's stops and the Baseline's plan gives the Baseline's numbers | 597 of 613 cases exactly equal, so not literally every case. In 14 the car was in the pits at that very moment and its new tyre was not visible yet; in 2 (Melbourne 2026) the source shows new tyres without a stop |
| L2a finishing error falls from moment to moment (412 cases) | **Met**: 2.04, 1.85, 1.73 and 1.40 places at the start and 5, 10 and 20 laps later |
| L2b 80 % ranges hold 75–85 % | **Missed**: they hold 85.4 % (resampling the races: about 84 to 88 %). They are a little too wide |
| L3a finishing error below that of the forecast frozen at the start, 2024 | **Met**: 2.39 → 1.93 → 1.73 places (from 20 %; start, +10, +20 laps) and 1.96 → 1.69 → 1.38 (from 40 %) |
| L3a, 2025 | **Met**: 2.34 → 2.07 → 1.75 and 1.93 → 1.78 → 1.42 |
| L3a, 2026 | **Met**: 1.92 → 1.82 → 1.77 and 1.80 → 1.71 → 1.36 |
| L3b own simulated laps, place 10 laps later against the forecast | **Met**: 0.76 against 1.38 places (2024), 1.06 against 1.60 (2025), 1.13 against 1.27 (2026) |
| L4 nothing later than the moment is used | **Met**: removing all later rows changes no number (64 checks, three 2024 races) |
| L5 at true speed with three ghosts: 95 % of updates within 10 s; advice within 5 s for a car, 10 s for a team | **Missed**, all three: updates 90 % (188; typical 2.3 s, slowest 35 s); advice 56 % for a car (36 pieces) and 63 % for a team (35) |
| L6 the same recording twice gives identical ghosts | **Met**: three ghosts each, a clean feed and one with lost messages (Suzuka 2025) |
| L7 nothing else changes | **Met**: 112 simulated cases, the 12 stored ghosts and 24 pieces of advice identical to Milestone 33; all earlier tests pass |

**Following slows the advice.** L5 played 15 minutes of three 2025 races (3, 10, 16), each once with a car
and once with a team advised, two races at a time on one laptop. Two of the six were played again the
same way without ghosts: the typical wait for advice was 3.4 s instead of 6.3 s for a car (2025-03) and
7.4 s instead of 12.6 s for a team (2025-10). The ghosts' own process probably competes with the
advice for the processor; that was not examined. The first one to four updates of a run took 17 to
35 s, while models were loaded and the skipped start was caught up; without them 98 % came within 10 s.

**Two runs were repeated, and why.** L2 was first run with the older rule for the age of a new set and
the same ten seeds in every race (80 % ranges: 76.4 %, inside the target). The verdict is that of the
second run, with the final code and seeds of their own. L3 was first scored with a script that knew
the tyre a car in the pits had fitted one lap before it can be seen, for the ghost and the frozen
forecast alike, and with ghosts that did not take over used sets; the numbers changed by at most
0.05 places and no verdict changed. Runs never had that look-ahead.

### Limits

* What the car would really have done with other stops cannot be observed. L3 tests the method with
  the car's own stops and its laps with simulated ones; only L2 tests other stops, in the simulator's
  own world.
* **The gap followed drifts towards the ghost** in L2 (1.5 s after 20 laps), at least partly because
  the simulator counts a newly fitted set one lap older after its out-lap than the lap data and the
  tyre model's training do. This affects every simulated stop, not only ghosts, and was not changed.
* Ghosts retain the known faults of stops around a safety car (Milestones 32 and 33).
* The first update after a stop assumes the tyre of a car still in the pits; it is corrected on the
  next lap.
* Starting from an earlier lap, a teammate's or rival's moves and driver instructions are not
  possible while following.
