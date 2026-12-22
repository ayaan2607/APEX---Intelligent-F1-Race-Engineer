# Ghost Simulation: audit and implementation plan (Phase 1)

Status: **proposal, not approved**. Written 2026-12-22. No code, schema or dependency has been
changed for it. Implementation starts after Milestone 29 finishes and only once this plan is approved.

## 1. What already exists

The core simulation pieces already exist; little of the feature has to be built from scratch.

| Need | Already in APEX | Where |
|---|---|---|
| Monte Carlo race simulator, vectorised over iterations | Yes: pace, tyre wear, fuel, pit loss, SC/VSC, passing, retirements; named random streams per seed | `simulation/engine.py` (decision S3) |
| Start from a mid-race moment | Yes: `RaceState` (race times, tyre ages, stops, track status) | engine, decision W1 |
| Same random numbers for two plans (paired comparison) | Yes: `simulate(..., variants=...)` | engine |
| Race time of every car after every lap | Yes: `trace=True` gives `race_time_by_lap[iteration, car, lap]` | engine |
| Race snapshot at a moment | Two builders, both shared: from the as-of feature store (`snapshot_from_features`) and from the event feed at our car's line crossing (`snapshot_on_time`) | `simulation/snapshot.py` |
| Snapshot → simulator setup with today's models (tyre v5, pace, pit loss, safety car, overtaking, start) | Yes: `mid_race_setup`, `policy_setup` | `simulation/snapshot.py`, `strategy/decision_runs.py` |
| A world in which the real race is kept and only our car changes | Yes, the **replay world**: rivals keep their real stops, real neutralisations and retirements | `strategy/decision_eval.replay_setup` (decision X5) |
| Rivals who stop by forecast instead | Yes: stop policy v3 (tyres, laps left, track status, covering the car behind) | `models/stop_policy.py` |
| Outcome metrics | Expected position and points, 10/90 % positions, P(gain), P(lose), position after the stop, worst-case points | `strategy/optimiser.PlanOption` |
| Robustness checks | Sensitivity cases (pit loss ±, wear ±, pace ±, …) | `strategy/optimiser.perturbations` |
| Two cars together | Joint team plans, double-stack loss | `strategy/team.py` (M07) |
| A what-if today | One alternative pit plan for the advised car, during a replay or simulated feed, simulated next to APEX's plan with the same draws, labelled HYPOTHETICAL, **not stored** | `recommendation/what_if.py`, decision R7; Replay page |
| Validation of plans | `check_plan`: stops in range, in order, at most two; two-compound rule warning | `recommendation/what_if.py` |
| Storage for scenarios | `strategy.scenario` (kind ACTUAL / PREDICTED / **HYPOTHETICAL**, strategies, assumptions) and `strategy.simulation_run` (seed, iterations, model versions, setup hash, summary, code version) | `storage/schema.py` |
| Labels | Every API answer carries LIVE / REPLAY / SIMULATED / HISTORICAL; what-ifs are marked hypothetical | `api/envelope.py`, decision D-series |
| Interface | Streamlit dashboard behind a FastAPI API, Altair charts, five pages | `dashboard/`, `api/` |

## 2. What is missing

1. **No lasting scenario.** A what-if is answered once and forgotten: no name, no saving,
   no duplicate, no resume, no list of branches from one race.
2. **Only the end result.** The answer is a finishing-position summary. The engine traces race
   time per lap, but stops per lap, tyre age per lap and lap times are not returned, so the
   lap-by-lap Reality vs Ghost charts cannot be drawn yet.
3. **Only the advised car, and only inside a running replay.** There is no way to pick any
   driver at any lap of a stored race without starting a replay first.
4. **The world is all-or-nothing.** Either every safety car and rival stop is real (replay world)
   or every one is random (forecast). A ghost that follows a race as it unfolds needs "real up
   to now, forecast after": the engine's `neutral_schedule` covers the whole race, and a car
   either keeps fixed stops or follows the stop policy from the start.
5. **No conditional interventions.** "Pit if a safety car comes out between laps 20 and 30"
   can't be expressed; only fixed laps. (The engine can bring a stop forward under a
   neutralisation, `sc_pit_window`, but only for planned stops in general.)
6. **Live runs can't take commands from the dashboard.** Real live sessions are started from
   the command line (to keep the OpenF1 login there), and the API can control only runs it
   started itself. A live ghost needs a way in.
7. **Tyre sets are not known.** Our data hold which Pirelli compounds an event uses, not how many
   sets of each a driver has left. Any set limit would be an assumption and must be shown as one.
8. **Driver instructions are not modelled** ("push", "save tyres", "hold position"). Nothing in
   our data measures their effect. They stay out of scope until a model for them exists.

## 3. Key design choices

### 3.1 Three timelines, not two

| Timeline | What it is | Label |
|---|---|---|
| **Reality** | What really happened, from stored laps. In a live race it is filled in lap by lap | HISTORICAL / LIVE / REPLAY |
| **Baseline** | The simulator replaying the cars' real plans from the branch point | SIMULATED |
| **Ghost** | The simulator with the user's change, **same random numbers** as Baseline | HYPOTHETICAL |

**The effect of a decision is Ghost − Baseline, never Ghost − Reality.** The simulator has its own
error (mid-race forecast error 1.2–2.3 places, depending on how much race is left). Comparing a
simulation with reality would blame the decision for that error. Baseline vs Reality is shown
separately as "how well the simulator follows this race" on every scenario.

### 3.2 One world rule for history and live: "known up to now, forecast after"

A ghost holds a **branch point** (session, lap, moment) and a **knowledge point** (the latest
moment whose facts it uses).

- Up to the knowledge point, safety cars, VSCs, red flags, retirements and rivals' stops are real.
- After it, they are drawn by the existing models: safety-car hazard, retirement rate, stop policy v3.

So:
- **Historical, "with hindsight":** the knowledge point is the flag. This is the replay world of
  X5: everything but our car is real.
- **Historical, "as known then":** the knowledge point is the branch point. Only facts up to the
  intervention are used, as a strategist would have had them.
- **Replay or live, following the race:** the knowledge point moves forward with the race. The
  ghost is recalculated each lap with the new facts. The ghost car's own state is never reset to
  reality: it stays the simulated car that took the other decision.

The same code serves all three. No second race-state engine and no second strategy engine:
- snapshots come from the existing builders;
- setups come from `mid_race_setup` / `replay_setup`;
- simulation is `simulate`.

**Rivals react or not, as a stated assumption.** With "rivals keep their real stops", a rival can't
answer the ghost's undercut. With "rivals follow the stop policy after the branch", they can, but
the policy over-predicts stops (3.6 % against 2.8 % of car-laps in 2025). Both choices are
offered, and the scenario shows which was used.

### 3.3 Scenarios are immutable and versioned

- A scenario is never changed.
- "Modify" makes a new revision that links to its parent; "duplicate" makes a copy with a new name.
- Each scenario stores:
  - base session and branch point;
  - the snapshot (as JSON plus its SHA-256);
  - drivers and interventions;
  - world settings (knowledge point, rival behaviour);
  - iterations and seed;
  - model and engine versions, code version;
  - creation time.
- Results are stored per calculation, so a live ghost recalculated 40 times keeps all 40.
- Stored race data are only read. A test checks that the race's events, feature files and
  database rows are byte-identical before and after a ghost run.

## 4. Data flow

```
stored race (feature store, events)      running replay / live run
            │                                       │
            ▼                                       ▼
   snapshot_from_features              adviser.picture → snapshot_on_time
            └──────────────┬────────────────────────┘
                           ▼
                 RaceSnapshot at the branch point
                           │  + facts up to the knowledge point
                           ▼
           ghost.world: setup for Baseline and for each Ghost
           (mid_race_setup / replay_setup, partial schedule, rival mode)
                           │
                           ▼
           simulate(variants=[baseline, ghost A, ghost B…], trace=True)
                           │
                           ▼
       lap-by-lap summary: positions, gaps, stops, tyre age, lap times
       (median and 10/90 % per lap), final distribution, P(gain), points
                           │
              strategy.ghost_result (append-only)
                           │
                    API /ghosts…  →  dashboard "Ghost" page
```

## 5. Files affected (planned)

**New:**
- `src/apex/ghost/` — a new intelligence package. `import-linter` gets a contract placing it with
  the other intelligence modules, above simulation and strategy, below API.
  - `scenario.py` — interventions, scenario and revision types, validation against the race rules.
  - `world.py` — setups for Baseline and Ghosts from a snapshot and a knowledge point.
  - `run.py` — runs the simulation and turns traces into lap-by-lap summaries.
  - `compare.py` — compares scenarios: best expected result, lowest expected time, highest risk,
    most robust across the sensitivity cases.
- `src/apex/storage/repositories/ghosts.py` — reading and writing scenarios and results.
- `migrations/versions/0020_ghost_scenarios.py` — new tables `strategy.ghost_scenario` and
  `strategy.ghost_result`, append-only like `recommendation`. **This is a schema change and needs
  your approval.**
- API routes: `POST /ghosts`, `GET /ghosts`, `GET /ghosts/{id}`, `POST /ghosts/{id}/revisions`,
  `POST /ghosts/{id}/duplicate`, `POST /ghosts/{id}/calculate`.
- Dashboard page "Ghost", and CLI `apex ghost create|list|show|calculate`.
- `docs/models/ghost.md`, ARCHITECTURE milestone rows and decisions (G-series), data dictionary entries.

**Changed:**
- `simulation/engine.py`:
  - the trace also returns stops and tyre age per lap;
  - `neutral_schedule` may leave future laps open;
  - a car may keep its real stops up to a lap and follow the stop policy after.
  
  Old draws must stay identical, checked by the existing reproducibility tests, and the engine
  version is bumped.
- `recommendation/what_if.py` — becomes a thin call into `ghost` so the Replay page's what-if
  uses the same code (decision R7 is replaced, not duplicated).
- `streaming/advised_run.py` — a running replay can answer "create a ghost here" and
  "recalculate my ghosts" (Phase 5).

**No new dependencies:** charts use Altair, which is already installed.

## 6. Interventions supported, by phase

| Intervention | Phase |
|---|---|
| Pit now (next lap), pit on lap N, stay out (remove a planned stop), move a stop later or earlier | 2 |
| Compound for each future stint; full stint sequence; up to three further stops (today two) | 2 |
| Any driver, any lap of a stored dry race | 2 |
| Undercut / overcut against a named rival: shortcut that sets "stop one lap before / after him" and reports P(ahead of him) | 3 |
| Pit under SC/VSC: "if neutralised between laps a–b, stop; otherwise plan X" | 3 |
| Both team cars changed together; double-stack loss; team order as an explicit assumption (one car lets the other by) | 3 |
| Rivals react (stop policy) instead of keeping real stops | 3 |
| Live / following-the-race ghosts | 5 |
| Driver instructions (push, save, hold) | not planned: no model or data |

Validation refuses:
- stops outside the race;
- stops while the car is in the pit lane, or for a retired car;
- wet races and races already stopped (the simulator does not cover them);
- compounds not in our compound list.

It warns, without refusing:
- when the two-compound rule would be broken;
- when the car's tyre history is doubtful (Milestone 28 flag);
- that tyre-set counts are unknown.

## 7. Phases as milestones

The engine is already Monte Carlo. Distributions, intervals and P(gain/lose) come with Phase 2
rather than waiting for Phase 4. Phase 4 becomes checking that those intervals are honest.

| Milestone | Phase | Contents |
|---|---|---|
| **30** | 2: Historical ghost | Ghost package, engine trace extension, schema 0020, CLI, API, Ghost page (race, lap, driver, interventions, Reality / Baseline / Ghost charts), no-intervention validation |
| 31 | 3: Advanced | Rival / undercut / overcut shortcuts, conditional SC/VSC stops, team interventions, rivals react, multi-scenario comparison with robustness |
| 32 | 4: Uncertainty check | Interval coverage of Baseline against reality, calibration of P(ahead of a rival) on real undercuts, runtime limits |
| 33 | 5: Live | Ghosts during a replay or simulated live feed that follow the race; a way for command-line live runs to take ghost requests; data age shown |

## 8. Validation (Milestone 30 in detail)

Counterfactual outcomes can't be observed, so validation checks what can be checked.

1. **No intervention:** Baseline should follow reality.
   - From 20 / 40 / 60 / 80 % distance in 2023–2024, compare Baseline's lap-by-lap positions and
     finishing position with reality: position error and the share of real positions inside the
     50 % and 80 % intervals.
   - Targets are written before running and are not loosened afterwards.
   - The hindsight world should beat the existing forecast numbers (2.32 / 1.82 / 1.55 / 1.16
     places), because it knows the safety cars.
   - 2025 is scored once. **All seasons have been scored before, so results are labelled
     "already seen."**
2. **Real decisions as a test of effects.** For real stops of 2023–2024 where a car stopped while
   a rival ahead stayed out, branch one lap before. Then check how often the ghost's P(ahead of
   him after both stops) matches what really happened (calibration, Brier score). This tests the
   undercut maths on decisions that did happen. It still can't test decisions that never happened.
3. **Determinism:** the same scenario, seed and versions give identical numbers; a stored
   scenario recalculated gives its stored result.
4. **Isolation:**
   - changing or recalculating scenario B leaves scenario A's rows unchanged;
   - the race's source data are unchanged (hashes before and after);
   - two ghosts in one race don't share state.
5. **Rule and data tests:** each refusal and warning in §6; a race without pit records; a car with
   a doubtful tyre history; a retired car; Miami 2025 laps 2–24 missing.
6. **Engine regression:** all existing simulation tests and reproducibility hashes unchanged after
   the trace extension.
7. **Interface:** an API test that every ghost answer is labelled hypothetical; dashboard page
   started from the Docker image and checked in the browser.

## 9. Risks and limits (to be written into `ghost.md`)

- **Rivals don't react in the hindsight world.** In races where most of the field stopped under
  a late safety car (Montreal, Barcelona, Imola 2025), a ghost that stays out looks far too good.
  This is a known limit of the replay world; such races are flagged on the scenario.
- **Rivals over-react in the policy world:** stop policy v3 predicts too many stops.
- **Gaps between laps are not modelled.** The engine works lap by lap, so position changes within
  a lap and exact pit-exit traffic are estimates.
- **Tyre curves** flatter long soft stints; a stint limit guards against it. Very long ghost stints
  are uncertain and are flagged.
- **Unknowns:** fuel loads, engine modes, tyre sets left and damage aren't observed. They're
  covered by the pace and wear uncertainty, not modelled.
- **Speed:** a full-race comparison of four scenarios at 1,000 iterations should take seconds, but
  this has not been measured. Iterations are configurable and the page shows the time taken.
- **Advice and alerts in 2026 are weak** (documented). The ghost simulates; it doesn't claim a
  ghost plan is the best one unless the scenario comparison and its sensitivity cases agree.

## 10. Needs your approval

1. This design: three timelines; effect = Ghost − Baseline; one world rule with a knowledge point.
2. Schema migration 0020 with two append-only tables.
3. Extending the engine's trace and schedule (engine version bump, existing results reproduced).
4. Milestone 30 = Phase 2 as described, after Milestone 29.
