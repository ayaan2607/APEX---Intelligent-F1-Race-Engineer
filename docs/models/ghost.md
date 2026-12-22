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

