# APEX – Technical Architecture

| | |
|---|---|
| Status | **Approved** 2026-12-14 (v0.1) |
| Scope | All eight intelligence modules (M01–M08) and all additional capabilities in `CLAUDE.md` |
| Change policy | Architectural changes are proposed and approved before implementation; record them in §13 |

---

## 1. Environment baseline (2026-12-14)

| Item | Value | Consequence |
|---|---|---|
| OS | Windows 11 | Mind paths, case handling, async event-loop policy, PyMC C compiler |
| Python | System 3.14.6; 3.13 also installed | Project venv pinned to **3.13** (ML library wheel availability) |
| Docker | Desktop 29.6.2 | PostgreSQL (and later MLflow, Mosquitto, Redis) run in Compose |
| PostgreSQL / Redis | Not on host | Containers only |
| Hardware | i7-14700HX (28 threads), **15.7 GB RAM**, RTX 4060 Laptop, ~350 GB free | RAM is the binding constraint: never load full telemetry history in memory. GPU optional, training only |

---

## 2. Architectural drivers

1. **One engine, two clocks.** Research, replay and live modes run the same race-state, intelligence, simulation and strategy code; only the event source and clock differ.
2. **No leakage by construction.** Features and predictions are computed from a race state built only from events *available* at that moment.
3. **Observed, inferred and predicted are distinct types.** Unknown is an explicit value with a reason.
4. **Distributions everywhere.** Models return distributions; the simulator propagates them.
5. **Regulation eras.** 2018–21, 2022–25 (ground effect) and 2026+ (new chassis/PU/tyre rules) are different regimes; rules are per-season configuration, never hard-coded.
6. **Live latency budget.** Strategy refresh within ~5 s of a `LapCompleted` event (target, to be measured).

---

## 3. System architecture

Modular monolith, one Python package `apex`, dependencies pointing inward, enforced by `import-linter` (contracts in `pyproject.toml`).

```
                 ┌──────────────────────────── 10. API & Frontend ─────────────────────────────┐
                 │  FastAPI (REST + WebSocket)        Streamlit dashboard        CLI            │
                 └───────────────▲──────────────────────────────▲──────────────────────────────┘
                                 │ recommendations, state, alerts│
┌────────────── 9. Live & Replay Processing ──────────────────────┴─────────────────────────────┐
│  LiveSource (OpenF1 MQTT/WS)  ReplaySource (event log + ReplayClock)  →  EventBus (in-process) │
│  → Reorder/Dedup buffer → RACE STATE ENGINE → Signal detector → Recompute scheduler          │
└───────────────▲───────────────────────────────────────────────┬──────────────────────────────┘
                │ CanonicalEvent                                 │ RaceState (as-of t)
┌───────────────┴────────┐   ┌──────────────── 6. Intelligence Modules ─────────────────────────┐
│ 2. Ingestion & Valid.  │   │ M01 Tyre  M02 Pace  M03 Practice  M04 PitWindow  M05 Context      │
│ normalise, IDs, UTC,   │   │ M06 Competitor  M07 Team   + Weather/Track, Anomaly               │
│ validate, dedup, QA    │   └──────▲──────────────────────────▲─────────────────────▲──────────┘
└───────────────▲────────┘          │ predictive interfaces    │ evaluate()          │ optimise()
┌───────────────┴────────┐   ┌──────┴──────────┐   ┌───────────┴────────┐   ┌────────┴──────────┐
│ 1. Source adapters     │   │ 5. ML models    │◄──│ 7. Simulation      │◄──│ 8. Strategy opt.  │
│ FastF1 OpenF1 Jolpica  │   │ (registry,      │   │ deterministic + MC │   │ candidates, RH,   │
│ Open-Meteo             │   │  MLflow)        │   │ scenario generator │   │ risk, team joint  │
└────────────────────────┘   └──────▲──────────┘   └────────────────────┘   └───────────────────┘
                              ┌─────┴──────────┐
                              │ 4. Features    │   (pure functions of RaceState / historical tables)
                              └─────▲──────────┘
        ┌───────────────────────────┴─────────────────────────────────────────────┐
        │ 3. Domain models & race state  (entities, value types, event schema)     │  ← depends only on core
        └──────────────────────────────────────────────────────────────────────────┘
 Cross-cutting: storage (Postgres/Parquet repositories), config & regulations, versioning,
                explainability, uncertainty, recommendation audit, logging/metrics
```

Rules:

- `apex.core` imports nothing from APEX; `apex.domain` imports only `apex.core`.
- Simulation, strategy and intelligence depend on `domain` and on **Protocols** for models, never on a data-source adapter, ingestion, streaming or the API.
- Adapters translate provider data into `CanonicalEvent`s or domain tables; provider types never cross the ingestion boundary.
- Event bus is in-process (asyncio). MQTT is used only because OpenF1's real-time feed uses it.
- Every computed artefact records data snapshot, feature-set version, model version, engine version, config hash, git commit and RNG seed.

### Layer order enforced by import-linter (high → low)

```
apex.api | apex.dashboard | apex.cli
apex.streaming
apex.recommendation
apex.ghost              [Milestone 30]
apex.intelligence
apex.strategy
apex.simulation
apex.models
apex.features
apex.racestate
apex.domain
apex.core
```

`apex.sources`, `apex.ingestion` and `apex.storage` sit outside this chain and are governed by forbidden-import contracts (see `pyproject.toml`).

---

## 4. Module relationships

```
Foundation:  domain ← sources ← ingestion ← storage ← features
Support:     Weather/Track ─┐   Anomaly ←── M02 residuals
Auxiliary models required by the simulator:
             PitLossModel, SafetyCarHazardModel, OvertakeModel/TrafficModel, StartModel (lap 1)

M01 Tyre        ← features, Weather/Track
M02 Pace        ← features, M01 (tyre- and fuel-corrected base pace), Weather/Track
M03 Practice    ← M01 + M02 (shared models, practice context, wider fuel prior)
Simulation      ← M01, M02, M03 (pre-race priors), PitLoss, SC hazard, Overtake, Weather
M06 Competitor  ← RaceState, M01, M02, Anomaly, PitWindowEvaluator (rivals' windows)
M04 PitWindow   ← Simulation, M06 (rival profiles and likely responses)
M05 Context     ← Simulation, M04, M06, Weather
M07 Team        ← M05, M04, M06, Simulation (joint action space), championship standings
M08 Live        ← orchestrates everything through the Race State Engine; owns no models
Recommendation  ← M04/M05/M07 outputs + Explainability + Uncertainty + Audit
```

The car-agnostic `PitWindowEvaluator` lives in `apex.strategy` so M04 and M06 both depend on it rather than on each other.

---

## 5. PostgreSQL schema

Alembic migrations on SQLAlchemy 2.0, with a `schema_version` table. Telemetry stays in Parquet; Postgres keeps an index.

**`ref` – reference and identity**

| Table | Key columns |
|---|---|
| `season` | year PK, regulation_era, rules_config_ref |
| `circuit` | circuit_id PK (stable APEX slug), name, country, lat/lon, timezone |
| `circuit_layout` | layout_id PK, circuit_id FK, valid_from/to, length_m, corners, pit_lane_length_m, pit_speed_limit_kph |
| `team` / `team_season` | team_id; (team_id, year), constructor name, power-unit supplier |
| `driver` | driver_id PK, code, names, dob |
| `event` | event_id PK, year, round, circuit_layout_id, format (conventional/sprint), start_utc |
| `session` | session_id PK, event_id FK, type (FP1–3, SQ, S, Q, R), start/end_utc, status |
| `session_entry` | (session_id, driver_id), team_id, car_number |
| `compound_allocation` | (event_id, nominal SOFT/MED/HARD/INTER/WET) → pirelli_c_number, source |
| `source_id_map` | (provider, entity_type, external_id) → apex_id |

**`core` – observed facts** (every row: `source`, `ingestion_run_id`, `quality_flags`)

| Table | Key columns |
|---|---|
| `lap` | (session_id, driver_id, lap_number), lap_start_utc, lap_time_ms, s1/s2/s3_ms, pit_in/pit_out, is_deleted, deletion_reason, track_status_set, is_accurate, position_at_end |
| `stint` | (session_id, driver_id, stint_no), compound, tyre_age_at_start, is_new (nullable = unknown), lap_start, lap_end |
| `pit_stop` | session_id, driver_id, lap, pit_in_utc, pit_out_utc, lane_duration_ms, stationary_ms (nullable) |
| `weather_obs` | session_id, ts_utc, air_c, track_c, humidity, pressure, rainfall, wind_speed, wind_dir, source |
| `race_control_msg` | session_id, ts_utc, category, flag, scope, sector, driver_id, message (original text) |
| `track_status_period` | session_id, status (GREEN/YELLOW/SC/VSC/VSC_ENDING/RED), start_utc, end_utc |
| `penalty` | session_id, driver_id, type, seconds, issued_utc, served_utc, source_msg_id |
| `session_result` | session_id, driver_id, position, status, points, grid |
| `telemetry_manifest` | (session_id, kind), status, windows planned/cached/failed, parquet_path, sha256, row and driver counts, sample range, validation (G3; one file per session and stream, not per driver) |

**`meta` – provenance and quality**: `ingestion_run`, `raw_artifact`, `data_quality_issue`, `data_freshness`.

**`live` – event sourcing**: `event_log` (append-only, list-partitioned by season), `event_log_session` (per-session generation manifest and hash), `replay_run` (implemented in Milestone 6; see `docs/data_dictionary/live.md`); `live_run`, `live_event` (Milestone 18, migration 0016); `alert`, `advice_status` (Milestone 19, migration 0017); `run_board` (Milestone 20, migration 0018); `race_state_snapshot` later (H5).

**`ml`**: `feature_set` (definition and hash per version) and `feature_file` (per-session Parquet index; Milestone 7, see `docs/data_dictionary/features.md`); `model_version` (registered models with configuration, training-data hash, metrics, artefact hash and MLflow run; Milestone 8, see `docs/data_dictionary/models.md`); `prediction`, `prediction_outcome`, `experiment` later.

**`strategy`**: `scenario` (kind ∈ ACTUAL / PREDICTED / HYPOTHETICAL) and `simulation_run` (Milestone 12, migration 0010; assumptions are a JSONB column of each rather than a separate `scenario_assumption` table; see `docs/data_dictionary/strategy.md`); `pit_window` (Milestone 13, migration 0011); `strategy_evaluation` (Milestone 14, migration 0012); `competitor_profile` (Milestone 15, migration 0013); `team_evaluation` (Milestone 16, migration 0014); `recommendation`, `recommendation_alternative`, `recommendation_audit` (Milestone 17, migration 0015).

---

## 6. Common event schema

Envelope (all sources):

| Field | Meaning |
|---|---|
| `event_id` | Deterministic UUIDv5 of (provider, endpoint, natural key): idempotent dedup |
| `schema_version` | Versioned evolution |
| `event_type` | Closed enum (below) |
| `session_id`, `driver_id?`, `lap?` | Canonical APEX IDs |
| `event_time_utc` | When it happened on track |
| `available_at_utc` | When the information became knowable. Replay releases events by this field |
| `source_time`, `ingest_time_utc` | Provider timestamp (original preserved), arrival time |
| `source` | provider, endpoint, source record ref, source sequence |
| `mode` | LIVE / REPLAY / SIMULATED; delayed historical data can never be LIVE |
| `quality` | estimated, interpolated, conflicting_sources, late, partial |
| `payload` | Typed model per event type; unknown values are `None` with `unknown_reason` |

Event types: `SessionStatusChanged`, `TrackStatusChanged`, `RaceControlMessage`, `LapCompleted`, `SectorCompleted`, `PositionChanged`, `IntervalUpdate`, `PitEntry`, `PitExit`, `StintStarted`, `PenaltyIssued`, `PenaltyServed`, `CarRetired`, `WeatherObserved`, `Overtake`, `TelemetryBatch` (aggregated windows; raw 4 Hz rows go to Parquet), `DataGapDetected`, `Heartbeat`.

---

## 7. Race State Engine

```
Source → Normaliser → Validator → Deduplicator → Reorder buffer → Reducer → Derivers → Signal detector → Scheduler
```

1. Pure, deterministic reducer `apply(state, event) -> (state', changes)`; injected clock (`WallClock` / `ReplayClock`); per-sequence `state_hash` for reproducibility tests.
2. `RaceState` = session metadata, clock, track status, weather, `CarState` per driver, race-control log, per-field freshness. Fields are `Observed[T]`, `Derived[T]` or `Unknown(reason)`. Predictions live outside the state, keyed by `state_seq`.
3. Ordering by `event_time_utc` through per-source watermarks (configurable lateness).
4. Duplicates dropped by `event_id`.
5. Events later than the watermark: reload nearest snapshot, re-reduce, emit `StateRevised`. Issued recommendations are never rewritten; they are flagged as issued on incomplete information.
6. Missing events: cadence monitors emit `DataGapDetected`, lower freshness and widen uncertainty. Never fill gaps with invented values.
7. Snapshots every leader lap and on major signals.
8. Signals trigger debounced recomputation of affected modules.
9. Research mode uses the same engine: training features come from `state_at(session, t)`.

---

## 8. External data sources

| Source | Provides | Limitations |
|---|---|---|
| FastF1 | **Deferred (E1):** since 2026 the F1 timing server it reads returns HTTP 401 without an F1TV subscription login. Laps, sectors, stints, compound, tyre life, pits, race control, track status, weather (~1/min), car telemetry and position (~4 Hz) | Detailed timing from 2018. Irregular, unsynchronised telemetry. Missing/inaccurate laps. Slow, large telemetry loads. Unofficial data, non-commercial use. Not a supported live API |
| OpenF1 | Historical (2023+, free, no login; 3 requests/s and 30/min; CC BY-NC-SA 4.0): laps, intervals, positions, stints, pits, race control, weather, car data, location, radio URLs, overtakes. Real-time via MQTT/WebSocket | Real-time requires authenticated paid tier. Per-tier rate limits (verify at implementation). Intervals race-only, every few seconds. Live still lags a few seconds |
| Jolpica | Schedules, results, standings, grids, pit stops (2011+), lap positions (1996+), circuits | No telemetry, no live. Burst and hourly rate limits |
| Open-Meteo | Historical reanalysis and forecasts | Grid-cell, not trackside. Forecast uncertainty. Non-commercial terms |
| Pirelli allocations | Nominal compound → C-number | No API; curated by hand with citations |

Never observable: fuel load, engine/ERS modes, tyre temperatures and pressures, damage, team intent, remaining tyre sets. Modelled as latent variables with wide priors, never presented as facts.

---

## 9. ML ↔ simulation ↔ strategy

Two-tier design: ML estimates parameters; a vectorised parametric race model simulates.

1. Models implement Protocols (`DegradationModel`, `PaceModel`, `PitLossModel`, `SafetyCarHazardModel`, `OvertakeModel`, `WeatherModel`, `RivalPolicy`) and return distributions.
2. At race start and each recompute, models produce per-car parameter sets with uncertainty.
3. Each Monte Carlo iteration samples parameters (epistemic) then per-lap noise (aleatoric), on arrays shaped `(iterations, cars, laps)`.
4. Candidate strategies are rule-feasible (season rules config), compared with common random numbers, pruned by successive halving.
5. Objective: E[points] or E[position] plus a risk term (CVaR, P(position loss)); team mode evaluates joint actions with per-driver constraints.
6. Receding horizon: re-optimise on each signal; commit only the next decision.
7. Sensitivity sweeps produce "conditions that would change the recommendation"; backtests use as-of states; ACTUAL / PREDICTED / HYPOTHETICAL kept separate.
8. Explainability: SHAP for tree models; decomposition of strategy deltas (tyre, pit loss, traffic, SC probability, rival response).

---

## 10. Computational and performance risks

| Risk | Mitigation |
|---|---|
| Monte Carlo cost (naive ≈ 4.5×10¹⁰ car-laps per evaluation) | Vectorisation, CRN, pruning, adaptive iteration counts, caching, multiprocessing; Numba only if profiling justifies |
| Live latency (~5 s target) | Debounced incremental recompute, precomputed pre-race parameters, latency metric |
| Telemetry volume (est. 10–30 GB Parquet) | Partitioned Parquet, Polars lazy scans, per-lap aggregates, never load all into 16 GB RAM |
| Download time / rate limits | Content-addressed raw cache, resumable idempotent runs, per-provider token buckets |
| 2026 regulation drift | Era features, era-aware validation, drift monitoring |
| Leakage | Race/season-grouped splits, as-of features, leakage tests in CI |
| PyMC on Windows | Use only where justified; start with empirical-Bayes / regularised models |
| Streamlit and live push | Poll FastAPI state via `st.fragment(run_every=…)`; WebSocket available for other clients |

---

## 11. Repository structure

```
APEX/
├─ CLAUDE.md  README.md  pyproject.toml  requirements-lock.txt  .env.example  .gitignore
├─ docker-compose.yml  Dockerfile                                                  [Milestone 20]
├─ docs/  architecture/  briefs/  adr/  data_dictionary/  model_cards/
├─ config/  settings, regulations/<season>.yaml, reference/ (curated CSVs)       [added when needed]
├─ data/  (git-ignored) raw/ interim/ processed/ cache/
├─ src/apex/
│  ├─ core/  domain/  sources/{fastf1,openf1,jolpica,weather}/  ingestion/  storage/
│  ├─ racestate/  features/  models/  intelligence/  simulation/  strategy/
│  ├─ streaming/  recommendation/  ghost/  api/  dashboard/  cli/
├─ tests/  unit/  integration/  (property/, fixtures/, e2e/ added when needed)
└─ notebooks/                                                                     [Milestone 7]
```

---

## 12. Milestones

| # | Milestone | Phase | Acceptance criteria | Status |
|---|---|---|---|---|
| 0 | Repo, environment, Compose (Postgres), CI skeleton, import-linter rules | 1 | pytest runs; Postgres healthy; lint, types and import contracts pass | **Done 2026-12-14** |
| 1 | Domain types, IDs, event schema, regulations config, DB migration v1 | 1 | Schema round-trip, UUIDv5 determinism, migration up/down | **Done 2026-12-14** |
| 2 | Reference ingestion (Jolpica) | 2 | Idempotent re-runs, provenance, rate limiter tested | **Done 2026-12-14** |
| 3 | OpenF1 session timing ingestion (2023+) with validation and quality report (E1) | 2 | One season reproducibly loaded; no silent drops | **Done 2026-12-14** |
| 4 | Jolpica laps and pit stops 2018–2022; Jolpica vs OpenF1 reconciliation 2023+ (E1) | 2 | Documented conflict rules, discrepancy report | **Done 2026-12-14** |
| 5 | Telemetry to partitioned Parquet with per-lap aggregates | 2 | Memory under budget; file index and hashes | **Done 2026-12-14** |
| 6 | Historical event generation and core Race State Engine | 3 / 11 core | Deterministic hashes; shuffled/duplicated/delayed property tests | **Done 2026-12-14** |
| 7 | EDA, as-of feature store, leakage tests (MLflow introduced here or M8) | 3 | Data dictionary; leakage tests in CI | **Done 2026-12-15** |
| 8 | M01 Tyre | 4 | Grouped CV vs baseline; interval coverage; model card | **Done 2026-12-15** |
| 9 | M02 Pace and anomaly detector | 4 | Same plus calibration | **Done 2026-12-15** |
| 10 | Auxiliary models: pit loss, SC/VSC hazard, overtaking/traffic, weather/track | 4–6 | Brier/log loss; pit-loss MAE | **Done 2026-12-15** (start model moved to 12) |
| 11 | M03 Practice → race priors | 5 | Held-out event comparison | **Done 2026-12-15** (practice pace did not beat qualifying plus form; see M3) |
| 12 | Simulation (deterministic → Monte Carlo), scenarios | 6 | Historical reproduction within stated error; seeded reproducibility; benchmark | **Done 2026-12-15, awaiting review** (corrected in 13 and 14: pre-race 50 % coverage 44 %, outside ±5 points; see S5, S6, W3) |
| 13 | M04 dynamic pit windows | 7 | Backtested undercuts, window calibration | **Done 2026-12-15, awaiting review** (corrected in 14: calibrated probabilities beat the historical rate, not the gap-only logistic; see W6, W8) |
| 14 | M05 context-aware optimiser | 8 | Sensitivity analysis; honest baseline comparison | **Done 2026-12-15, awaiting review** (beats the circuit's usual plan in simulation; no shown advantage over the teams' real stops; see X5) |
| 15 | M06 competitor profiles | 9 | Fact/inference/prediction separation; rival-pit metrics | **Done 2026-12-15, awaiting review** (stop forecast met 4 of 5 accuracy targets, calibration 0.031 against 0.030; it did not improve pit windows or the optimiser, see C6) |
| 16 | M07 team joint optimisation | 10 | Joint ≥ independent on team objective | **Done 2026-12-15, awaiting review** (2025: +0.04 simulated team points per decision [0.02, 0.07]; rarely changes the next lap; speed target missed in the test, see T3, T6) |
| 17 | Replay engine, recommendation builder, audit | 11 | Identical replayed recommendations; complete fields | **Done 2026-12-16, awaiting review** (2025: deciding on time costs nothing measurable, +0.003 simulated points per decision [−0.034, 0.033]; 156 of 156 records identical when replayed again and complete; slowest recommendations just over the time limits; see R2, R8) |
| 18 | Live ingestion with fault injection | 12 | Survives delayed/missing/duplicated/out-of-order feeds | **Done 2026-12-16, awaiting review** (simulated feeds only: 24 of 24 races of 2025 identical under every recoverable fault; 506 of 511 unrecoverable records reported, target all; no real session yet, see A6, L8) |
| 19 | Live strategy integration and alerts | 13 | Latency budget met; versioned history | **Done 2026-12-17, awaiting review** (simulated feeds only, 2025: 46 % fewer flips at 0.004 points per decision; 95 % of advice within 4.9 s per car and 8.8 s per team; undercut alerts missed their target and are off, see V5, V8) |
| 20 | API, dashboard, end-to-end validation, deployment | 14 | E2E tests; LIVE vs REPLAY labelling enforced | Done 2026-12-17, awaiting review: labels on every route and page; API = command line in 5 of 5 races; dashboard 2.6 s behind (95 %); advice for a car 8.3 s in containers (**missed**, target 5 s), 7.0 s without (**missed** too); installation and restore by the guide; see `dashboard.md` |
| 21 | Season check on 2026, then adapt | 4–14 | Every session loaded or its gap reported; no later race used; tyre and pace beat simple models; adapted no worse than old; 80 % ranges hold 75–85 %; advice beats the circuit's usual plan | Done 2026-12-18, awaiting review: races 12–23 run once after the freeze; pace, safety car, start and practice wear adapted and registered, response, overtaking and practice pace kept old; advice against the usual plan **missed** (−0.07 points, races 1–11 +0.81); 80 % ranges **missed** for tyre (72.9 %) and pit loss (61.4 %); drift warnings for 5 of 10 models; see `docs/models/season-check.md` |
| 22 | Stops under a safety car or VSC, 2026 pit losses | 4–14 | Cause found before changing; rules frozen before scoring; 2026 pit-loss error below 8.83 s with 80 % ranges 75–85 %; advice under SC or VSC no worse than the usual plan; overall no worse | Done 2026-12-18, awaiting review: cause is a neutralised stop assumed too cheap (2026 safety car 0.95 of a green stop, model 0.73) and a usual plan that could break the two-compound rule; split safety-car and VSC factors built but **not chosen** on 2023–2024 (better in 6 of 40 races); pit-loss target **missed**; advice under SC or VSC **missed** on 2026 (−0.87 points), met on 2025 (+1.45); usual plan fixed; see `docs/models/neutralised-stops.md` |
| 23 | In-season share of a neutralised stop | 4–14 | Rules frozen before scoring; a variant 0.5 % better and better in more than half of the 2019–2022 races with a neutralised stop; then 2025 and 2026 targets as in 22 | Done 2026-12-18, awaiting review: update built (`k` = 10, 30, 100 stops) and **not chosen** (best: −0.40 %, better in 19 of 45 races); no final score, nothing registered; implausible stop losses found (one of 2,509 s, 42 others); see `docs/models/neutral-share.md` |
| 24 | Stop losses measured against cars at the same moment | 4–14 | Rules frozen first; lower error and bias than the present measurement on generated races with a known loss; only then a new pit-loss model and one score on 2025 and 2026 | Done 2026-12-18, awaiting review: **not adopted** (error 5.6–6.1 s against 6.0 s, but bias −3.6 to −4.6 s against −2.4 s); stopped there, no model trained or scored, nothing registered; see `docs/models/stop-measurement.md` |
| 25 | Stint limits learned from real stints | 8 | Rules frozen first; better than 20/42/55 on 2023–2024; only then one score on 2025 and 2026 | Done 2026-12-18, awaiting review: **not adopted** (−0.16 to −0.20 points per decision over 2023–2024, −0.33 to −0.41 in 2024); stopped there, default unchanged; see `docs/models/stint-limits.md` |
| 26 | Tyre wear updated during the season | 4, 8 | Rules frozen first; lower wear error than the present curve on 2023–2024; then better advice; only then one score on 2025 and 2026 | Done 2026-12-20, awaiting review: **not adopted** (best version 0.3 % lower error, 0.5 % needed); stopped at the first test, planner unchanged; see `docs/models/season-wear.md` |
| 27 | More honest forecasts of rival stops | 9, 13 | Rules frozen first; lower log loss than the present forecast on 2023–2024; only then one score on 2025 and 2026 and a retest of the undercut alerts | Done 2026-12-20, awaiting review: **not adopted** (every correction at least 1.7 % worse); stopped at the choice, nothing changed; found that most of the 2025 overconfidence is faulty tyre data in two races; see `docs/models/stop-forecast.md` |
| 28 | Tyre history and close racing in the stop forecast | 2, 9, 13 | Part A: lap-1 tyres in the race state and lap features; only cars with another tyre history may change. Part B: rules frozen first; lower log loss than the present forecast on 2023–2024; only then one score on 2025 and 2026 | Done 2026-12-22, awaiting review: **Part A built** (race state v2, lap features v7; Monaco and Japan 2024 corrected, Belgium 2025 and 2026-16 left out as contradictory); **Part B not adopted** (both versions slightly worse); see `docs/models/close-racing.md` |
| 29 | Results measured again after the tyre corrections | 12, 15, 16, 17, 19 | Each out-of-date result run once with today's code, data and models, nothing tuned; old and new side by side, labelled already seen; a target turning to missed is written up as a fault | Done 2026-12-22, awaiting review: **no target turned from met to missed**; team speed now met; on-time advice closer to its limit (−0.031); the replay check of later events was out of date since Milestone 19 and matches 41 of 41 when given the same previous advice; Docker image rebuilt; see `docs/models/results-refresh.md` |
| 30 | Ghost Simulation, historical | 6, 9, 10, 11, 14 | One car of a stored race branched at a lap's end with other stops: Reality, Baseline and Ghost side by side (Q1–Q4); CLI, API and dashboard page; targets frozen before running (`docs/models/ghost.md`) | Done 2026-12-22, awaiting review: **2024 met all targets**; 2023 could not be run (no earlier season to calibrate on); **2025, run once, missed** the forecast comparison and coverage because of Montreal (stop records without tyre changes) and Barcelona (stops under a safety car costed too high); undercut calibration met in both; see `docs/models/ghost.md` |
| 31 | Advanced ghosts | 6, 7, 9, 11, 14 | Undercut or overcut against a named rival with its reply weighted, stops that depend on a safety car, teammate and team order, rivals and safety cars as separate settings, comparison with robustness, Replay's what-if on the ghost code (Q5–Q8, migration 0021); targets frozen before running (`docs/models/ghost.md`) | Done 2026-12-23, awaiting review: nothing old changed; the reply-weighted undercut chance beat the chance without the reply in both seasons, **missed** the cases' own rate in 2024 (0.2221 against 0.2211) and met it in 2025 (run once); comparisons identical to single ghosts and about 7 s; the undercut measure was found afterwards to compare too early and the ghost's rival figure was corrected; see `docs/models/ghost.md` |
| 32 | How far a ghost can be trusted | 7, 8, 11, 14 | Ghost ranges and rival chances checked on 2024–2025, two corrections with targets frozen before 2026 was scored once, the record shown on every ghost, runtime limits (Q9–Q10) | Done 2026-12-23, awaiting review: range correction **met** its targets in `as_known_then` (adopted) and **missed** in `hindsight` (73.4 % against 75 %); rival correction **missed** (not adopted); chances of 80 % or more came true 59 % of the time, 19 % where the simulated gap hardly varies, which the ghost now warns about; see `docs/models/ghost.md` |
| 33 | Field closing up behind a safety car | 6, 8, 9, 11 | Closing speed measured on 2023–2024 gaps; a gradual rule in the simulator; the new default only if seven targets frozen before scoring all hold (`docs/models/simulation.md`) | Done 2026-12-23, awaiting review: built and **not adopted**. Gaps, ghosts (2025 finishing error 1.95 → 1.51 places) and forecasts met; undercuts around a safety car improved (Brier 0.373 → 0.257) but **missed** the cases' own rate (0.124); advice as a safety car starts **missed** in one of two replay worlds; default and engine version unchanged |
| 34 | Ghosts that follow a race | 9, 10, 11, 14 | A ghost asked for in a replay, simulated or live run and updated every lap from what really happened (Q11–Q12, migration 0022); API and commands; the dashboard part only if the targets frozen before scoring hold (`docs/models/ghost.md`) | Done 2026-12-23, awaiting review: built, **off by default**. Finishing error falls while following in all three seasons (2024: 2.39 → 1.73 places after 20 laps); the 80 % ranges **missed** their target on generated races (85.4 %, allowed 75–85 %), so nothing was added to the dashboard; the speed targets were **missed** as well: following nearly doubles the wait for advice |
| 35 | Age of new tyres in the simulator | 6, 7, 8, 11 | A newly fitted set counted as in the lap data, in every place at once; the new default only if six targets frozen before scoring all hold for 2024 (`docs/models/simulation.md`) | Done 2026-12-24, awaiting review: built and **not adopted**. Tyre ages, gaps after stops (figures corrected in Milestone 36), ghosts and undercut chances met; replayed advice **missed** (2024: −0.107 points per decision, 90 % interval −0.203 to −0.025), almost all from extra stops; default, engine version and models unchanged |
| 36 | What a simulated pit stop costs | 6, 8 | Find why simulated stops looked too slow; correct the simulator if a cause is confirmed; a rule against extra stops without a clear gain (X10); targets frozen before scoring (`docs/models/simulation.md`, `docs/models/strategy_optimiser.md`) | Done 2026-12-24, awaiting review: the stops were right, **the measure of Milestone 35 was wrong** and is corrected, so nothing was changed in the simulator. The caution rule **met** its target in all three seasons (2025: +0.003 points per decision, 2024: +0.036) and is adopted for single-car advice |
| 37 | Tyre-age correction with the caution rule | 6, 8 | Retest the correction of Milestone 35 with the rule of Milestone 36; score the rule through whole races; targets frozen before scoring (`docs/models/simulation.md`, `docs/models/strategy_optimiser.md`) | Done 2026-12-24, awaiting review: the correction **missed** again (pooled −0.043 points per decision, 90 % interval −0.076 to −0.012) and stays off; the rule cannot stop extra stops the planner is wrongly sure of. The rule itself **met** its limits through whole races (+0.023 points per lap, 83 changes of mind against 95) and stays on |
| 38 | Live faults, cheap safety-car stops for every plan, tyre freshness in overtaking | 6, 8, 12, 13 | A live run survives a database outage and refuses impossible values; two planner changes, each adopted only if its targets frozen before scoring all hold (`docs/architecture/live_mode.md`, `docs/models/strategy_optimiser.md`, `docs/models/simulation.md`) | Done 2026-12-25, awaiting review: the live faults are **fixed**. Cheap stops **missed** (2025: −0.058 points per decision, pooled 90 % interval −0.078 to +0.099) and stay off. Tyre freshness met every target but one, the changes of mind through whole races (92 against 83, limit 1.10 ×): **missed**, stays off. No new models, engine version unchanged |
| 39 | A replay that decides again under a safety car; cheap stops retested | 8, 13 | The replay that judges advice lets the car react to a new safety car or VSC, used only if it agrees with real teams more than "never stops"; cheap stops adopted only if all targets frozen before scoring hold (`docs/models/strategy_optimiser.md`) | Done 2026-12-25, awaiting review: the replay **passed** (68.8 % against 63.3 %). Cheap stops gained +0.084 points per decision (90 % interval +0.028 to +0.148) and met every target but one: changes of mind through the races of 2025, 29 against 26 (limit 1.10 ×). **Missed**, stays off. No new models, no version change |
| 40 | Rivals react on the lap a safety car comes out; stops on nearly new tyres measured | 6, 8, 13 | A simulation starting on that lap gives rivals the stop chances of a first neutralised lap; switched on only if all targets frozen before scoring hold (`docs/models/simulation.md`) | Done 2026-12-25, awaiting review: every target **met**, switched **on**, simulator engine version 3. Rivals stopping under a new safety car 43.6 % (before 23.0 %, real 47.6 %). The advice is neither better nor worse (+0.001 points per decision, 52 of 928 answers changed). No new models, no migration |
| 41 | Stop model: rivals on nearly new tyres when a safety car comes out | 6, 9 | Own terms for tyres at most five laps old on the first neutralised lap; adopted only if all targets frozen before scoring hold (`docs/models/stop-forecast.md`) | Done 2026-12-25, awaiting review: first safety-car laps are forecast 9.9 % better and simulated rivals are closer to real, but later safety-car and VSC laps got 1.55 % worse (limit 1 %). **Missed**, stays off. Advice was not scored. No new models, no version change |
| 42 | Stop model: correct first safety-car laps only | 6, 9 | Two shifts on top of the unchanged stop policy, for tyres at most five laps old and for older ones; adopted only if all targets frozen before scoring hold (`docs/models/stop-forecast.md`) | Done 2026-12-26, awaiting review: all targets met, **on**. First safety-car laps are forecast 11.0 % better and no other lap changes. Advice got neither clearly better nor worse. New model version `stop_policy` v4 |
| 43 | Cheap safety-car stops tested once more on today's planner | 8, 13 | On for single-car advice only if all targets frozen before scoring hold, live speed first (`docs/models/strategy_optimiser.md`) | Done 2026-12-26, awaiting review: **missed** on live speed (95 % of waits within 6.4 s, limit 5 s), stays off; quality was not scored. Today's advice misses that limit too (5.6 s). No code change, no new models |
| 44 | One race screen under the user's control | 10, 14 | The user's own steps work in the browser: starts at lights out, no click lost, only the user ends a run (`docs/architecture/dashboard.md`) | Done 2026-12-26, awaiting review; advice unchanged |

---

## 13. Decision record

Assumptions A1–A16 from the proposal were approved on 2026-12-14 ("go ahead"). Where the proposal offered options, the default chosen is recorded here.

| ID | Decision |
|---|---|
| A1 | Master spec saved as `CLAUDE.md`; original brief kept in `docs/briefs/` |
| A2 | Python **3.13** project venv (`.venv`); 3.12 not installed |
| A3 | `pip` + `venv`; dependency ranges in `pyproject.toml`, exact pins in `requirements-lock.txt` (`pip freeze`). Revisit `uv` if resolution becomes painful |
| A4 | Detailed data 2018–2026 (FastF1); OpenF1 2023+; Jolpica history for reference and priors. **Revised by E1:** detailed timing with tyres from OpenF1 for 2023+ only; 2018–2022 from Jolpica without tyre data |
| A5 | Regulation eras handled via era features, era-aware validation, drift monitoring |
| A6 | **Open:** paid OpenF1 real-time access, postponed to shortly before the 2027 season (decided 2026-12-16). Until then live mode is tested against feeds labelled SIMULATED |
| A7 | "Our team" configurable per session; objective E[championship points] with configurable CVaR weight |
| A8 | Two-tier ML → parametric simulator |
| A9 | Event store and snapshots in Postgres; Redis deferred; MLflow in Docker backed by Postgres |
| A10 | Core Race State Engine built at Milestone 6, before modelling |
| A11 | Open-Meteo as supplementary weather source |
| A12 | Numba or similar only when profiling justifies it |
| A13 | Streamlit polls FastAPI for live updates |
| A14 | Personal, non-commercial use; no raw data redistributed in the public repo |
| A15 | Pirelli C-number allocations curated by hand with citations |
| A16 | Git on `main`; remote `origin` is the GitHub repository named by the user (resolved 2026-12-14) |
| D1 | MLflow container deferred from Milestone 0 to when the first model is trained (M7/M8), following "introduce dependencies when required" |
| D2 | `pydantic-settings` introduced in Milestone 0 for configuration and secrets (pydantic is needed for the event schema in Milestone 1 anyway) |
| B1 | Human-readable IDs: slugs for circuits, drivers, teams, lineages, layouts; `event_id` = `YYYY-RR`; `session_id` = `YYYY-RR-<type>`. Car numbers are never identity |
| B2 | Each team rebrand is its own `team_id`, linked by `lineage_id` |
| B3 | Alembic's `alembic_version` is the schema version (no separate `schema_version` table); `assert_schema_current` checks it |
| B4 | Tables are created by the milestone that first needs them; migration 0001 creates `ref` and `meta` only |
| B5 | SQLAlchemy Core table definitions; domain stays pydantic |
| B6 | Hypothesis for property tests; TOML (stdlib) for configuration |
| B7 | All 18 event payload types defined in schema version 1; `telemetry_batch` provisional |
| D4 | Migrations live in `src/apex/storage/migrations/` (not a top-level `migrations/`) so the installed package can check its schema revision at runtime |
| D5 | SQL `CHECK` regexes use plain groups: SQLAlchemy would read `(?:` as a bind parameter. `sql_regex()` adapts patterns and a test guards it |
| C1 | `httpx` is the HTTP client (Milestone 2); tests use its `MockTransport` |
| C2 | Migration 0002: `session.scheduled_date` and lifecycle `unconfirmed`. `completed` needs evidence (results); past sessions without evidence are `unconfirmed`; future ones `scheduled`. Jolpica drops cancelled events, so `cancelled` is not detected from it |
| C3 | Only sessions a source lists are stored; a missing expected session is a quality issue, never an invented row |
| C4 | A team is a Jolpica constructor entity; lineage comes from cited `config/reference/team_lineage.toml` |
| C5 | No provider data is committed: test fixtures are synthetic (`tests/fakes/`); `live_api` tests are opt-in |
| C6 | Raw-response cache: finished seasons cached permanently; the current season refreshed after 24 h; `--refresh` forces a re-fetch |
| C7 | Jolpica scope: seasons 1950→; events, sessions, drivers, teams and entries for requested seasons; entries from race, qualifying and sprint results only |
| C8 | Reference rows are updated in place; each change is a `value_changed` quality issue and the raw files keep both versions |
| E1 | FastF1 now needs an F1TV subscription (the F1 timing server returned 401 to anonymous requests on 2026-12-14). Chosen: Option B. Milestone 3 loads OpenF1 timing for 2023+; Milestone 4 loads Jolpica laps and pit stops for 2018–2022 and reconciles Jolpica with OpenF1; FastF1 is deferred to an optional later milestone. Tyre models train on 2023+ only unless FastF1 is added |
| E2 | Drivers missing from `ref.driver` (e.g. practice-only rookies) are created from OpenF1 names and reported (`driver_created`); their session entries are added |
| E3 | OpenF1 has no track-status endpoint; race-control messages are stored as published and track status is derived in Milestone 6 |
| E4 | Not loaded in Milestone 3: car data and location (Milestone 5), position and intervals (Milestone 6), team radio, overtakes, championship |
| E5 | No new dependencies for Milestone 3 |
| E6 | OpenF1 answers an empty query with 404 `No results found.`; this is cached and read as an empty list. `starting_grid` is keyed to the qualifying session, so it is stored against that session, as listed |
| E7 | Session timing responses are cached permanently once fetched 24 h after the session ended; sessions that are live or ended less than 30 minutes ago are never loaded |
| E8 | OpenF1 sessions are matched per meeting: the meeting's race identifies the APEX event (within 36 h), then sessions match by type. Found in the first real run: 2024 Brazil qualifying was postponed by rain, and Jolpica lists every 2024 Las Vegas session one day early. Stored start times are kept and each difference is a `start_time_differs` issue (warning above 2 h); superseded by F5 for corroborated starts |
| E9 | A stint with `lap_end = lap_start - 1` is OpenF1's way of reporting a stint with no completed lap; it is stored as given and reported (`empty_stint`). A driver already in `ref.driver` without a code is matched by the ID built from the full name |
| F1 | One source per session. `timing` tables hold OpenF1 rows from 2023 and Jolpica rows for 2018–2022; Jolpica race laps go into `timing.lap` (new `position` column, other columns null). The Jolpica timing pipeline refuses seasons from 2023 and never writes into a session holding another provider's rows. Jolpica has no sprint laps (checked 2026-12-14: 404) |
| F2 | Jolpica pit times (local time of day, no date) are converted to UTC with a cited circuit → IANA zone file (`config/reference/circuit_timezones.toml`) and `zoneinfo`; `tzdata` is a declared dependency on Windows. The raw time and stop number are kept. Stops over 120 s are kept and reported (`long_pit_stop`) |
| F3 | Jolpica race, sprint and qualifying results for 2018–2022 are stored in `timing.session_result` with `position_text`, `status_raw` and `grid`; flags are set only from unambiguous classification codes |
| F4 | Reconciliation (2023+) compares Jolpica with stored OpenF1 results, laps (1 ms tolerance) and pit stops (lane time 0.5 s, time 60 s) and records `source_discrepancy` issues per session and aspect; it never writes timing rows |
| F5 | Precedence: OpenF1 is the stored source for laps, pit stops and results from 2023, Jolpica before. Session start times: OpenF1 replaces a different stored start only when OpenF1's first lap of the session began 10 min before to 2 h after OpenF1's start (`start_time_corrected`); `ref.session.start_utc_source` records it and the Jolpica reference pipeline keeps it (`superseded_value`). Applied in 2024 to the six Las Vegas sessions, Brazil's rain-moved qualifying and race, and one delayed practice |
| F6 | First real runs: all of 2018–2022 and the 2024 reconciliation; other seasons on request |
| G1 | Telemetry (OpenF1 `car_data`, `location`; 2023+) is downloaded for all drivers in 5-minute half-open windows from 90 min before to 30 min after the session. Measured 2026-12-14: a whole-session request per driver took 23–118 s and two were cut off at ~90 s with HTTP 200; a 5-minute all-driver window took 26 s and was complete. OpenF1 needs the `date>=`/`date<` operators literally in the URL (encoded parameters give 500) |
| G2 | Every telemetry response is validated before it is cached (complete JSON, session key, timestamps inside the window, integer values); failures are retried and never stored. Raw telemetry is cached gzip-compressed; the artifact hash is that of the response as received |
| G3 | `timing.telemetry_manifest` is the session-level download manifest and file index, keyed (session_id, kind), replacing the sketched per-driver `telemetry_file`. Progress is written per window; runs resume from the cache; a failed session writes no file; completeness and validation are recorded per session. Selection is by season, event id and session type, so any OpenF1 season and session type can be added later without changing existing entries |
| G4 | Parquet: one file per session and stream, all drivers, Hive partitions `kind=/season=/session_id=` under `data/processed/telemetry`, zstd level 3, atomic rename, byte-identical when rebuilt; `format_version` (layout and validation/aggregation rules) triggers rebuilds from the cache. Values stored as given (throttle/brake 104 on a stationary car is an OpenF1 sentinel, counted separately); duplicates, conflicts, unknown car numbers and out-of-range values counted and reported |
| G5 | `timing.lap_telemetry`: per-lap car-data aggregates (sample-based, not distance-weighted), `apex_derived`, recomputed per session; laps without a derivable interval get no row |
| G6 | Polars introduced (Parquet I/O and aggregation); no pyarrow. Peak process memory is recorded in run stats; budget 1.5 GB per race session |
| G7 | First runs: 2024 Bahrain weekend (all sessions), then every 2024 race. Other sessions (practice, qualifying, sprint) and seasons are added later with `--sessions`/`--seasons` |
| G8 | Result of the first runs (2026-12-14): 29 sessions, 58 streams, all complete with 0 failed windows; 18.1 M car-data and 18.6 M location samples; 2,532 HTTP requests in about 1.5 hours; 315 MB compressed raw cache, 167 MB Parquet; peak memory 1,122 MB (budget 1.5 GB). A rerun made 0 requests and left every file and hash byte-identical. Findings are listed in the telemetry data dictionary |
| H1 | Events are generated from OpenF1 timing only (2023+). Jolpica laps (2018–2022) have no start times, so laps, stints and pit entries cannot be placed in time; those sessions are reported (`no_openf1_timing`) |
| H2 | Placement rules (full table in `docs/data_dictionary/live.md`): lap completion = start + lap time; OpenF1 pit time is the pit-lane **exit** (checked on every 2024 race), entry = exit − lane time and flagged `estimated`; a stint starts at the preceding pit exit; retirements at the last completed lap, knowable one lap later, `estimated`. `available_at = event_time` otherwise: live publication latency is not modelled. Events are `mode=replay`, with a stored payload hash re-checked on read; `events_sha256` per session ignores generation time, so reruns write nothing and changes need `--refresh` |
| H3 | Track status and session phase are derived in the reducer from race-control messages (VSC deployed / ending, safety car deployed, red flag, track clear, session started / finished / aborted), so live and replay share one implementation (completes E3). Observed `TrackStatusChanged` / `SessionStatusChanged` events, if a source ever provides them, set the value directly |
| H4 | Race-state positions: `position` holds only an observed source value; `order_at_line`, gaps and intervals at the line are derived from line crossings (laps, then crossing time). OpenF1 `position` and `intervals` stay unloaded (E4) until a later milestone |
| H5 | Engine: per-source watermark with 10 s lateness, sources quiet for 30 s stop holding others back, and the replay/wall clock also releases events; late events rebuild from the nearest in-memory snapshot (every leader lap, track-status change and 200 events); conflicting versions of an event resolve to the later-available one. Persisting snapshots (`race_state_snapshot`) is deferred to the dashboard/live milestones; each `replay_run` stores the snapshot hashes |
| H6 | Cadence monitor `cadence_v1`: in races and sprints, laps per driver silent for 4 min and weather for 3 min while running and not red-flagged produce one `DataGapDetected` each. A car that stops without a retirement record (classified retirement, disqualification) is reported as a gap |
| H7 | Result of the first runs (2026-12-14): 120 sessions of 2024, 103,155 events in 16 s; a rebuild changed nothing. Every session replayed in availability order and with random delays of up to 2 min: 120/120 identical final state hashes (73,713 events arrived late and were revised in). Findings in `docs/data_dictionary/live.md` |
| I1 | Feature set `lap` v1: one row per driver and lap n ≥ 2 of races and sprints; the cutoff is the availability of the driver's lap n−1 completion. Columns carry one role each: key, meta, feature (known at the cutoff), target (`target_*`), label (`label_*`, known only after the lap; for filtering and analysis, never inputs). Lap 1 has no row (StartModel) |
| I2 | As-of definition: a row's features are those of the engine state after exactly the events with `available_at_utc ≤ cutoff` (`apex.features.laps.features_as_of`). Rows are built in one availability-ordered pass; every value used carries its availability time and a later one raises `LeakageError`; each build re-derives 3 rows per session from truncated replays; property tests check every row under random publication delays |
| I3 | Only races and sprints are built by default; practice and qualifying features belong to practice intelligence (Milestone 11) |
| I4 | Pure definitions live in `apex.features`; the build pipeline (event-log reads, run recording, Parquet, `ml.feature_file`) lives with replay in `apex.streaming.features`, because the features layer may not import ingestion. Feature files: one Parquet per session under `data/processed/features/<set>/v<version>/`, byte-identical on rebuild; `ml.feature_set` refuses a changed definition under an existing version |
| I5 | Recent pace uses only laps run entirely under green, judged from race-control messages known at the cutoff; labels use each lap's own window, because OpenF1 can date a lap's start before the previous lap's end around red flags (2024 Japanese GP) |
| I6 | Exploratory analysis is three notebooks in `notebooks/` reading only the feature store; outputs are never committed (a test enforces it) and findings are written up in `docs/eda/`. `jupyterlab` and `matplotlib` form the optional `analysis` extra. MLflow stays deferred to Milestone 8 (no model is trained in Milestone 7) |
| I7 | OpenF1 timing for 2023 and 2025 loaded (2026-12-15): 230 sessions, 123,860 laps, 1,670 requests. Every race and sprint is complete (2023: 22 + 6, Imola cancelled; 2025: 24 + 6). 174 records were not stored, all in practice or qualifying (reserve drivers whose number, code or team cannot be resolved), plus one invalid 2025 Australia stint record; 2025 Azerbaijan qualifying has no laps in OpenF1 |
| I8 | Result of the first runs (2026-12-15): events for all 350 sessions of 2023–2025 (302,099 events); the 58 new races and sprints replay to identical final states with random delivery delays (54,097 late events). Feature set `lap` v1: 88 sessions, 82,142 rows, 4.6 MB, 264 truncated-replay checks passed, rebuild unchanged. Findings in `docs/eda/milestone-7.md` |
| T1 | M01 is judged on a forecast that can be checked without leakage: after a stint's first 3 clean laps, predict the times of its later clean laps (dry races, clean laps; wet sessions excluded). The model supplies only the change from the anchor laps, so the driver's base pace (M02) cancels; the anchor is the median of anchor time − model value, so one slow anchor lap does not move a stint's forecast. Track temperature and traffic are held at the last anchor lap's values |
| T2 | Lap time is modelled up to a constant per driver and race: fuel-and-track trend (one term: fuel burn and track evolution cannot be separated from race laps), compound offsets, wear per compound (optionally squared), warm-up of the first stint laps and race laps 2–3, track temperature, and traffic within 1/2/3 s; circuit-specific trend, offsets and wear shrunk to the season terms by ridge; Huber-weighted. Estimated within driver-race, where pit stops reset tyre age while laps keep counting |
| T3 | Validation protocol fixed before results: race-grouped 5-fold CV on 2023–2024 for selection (lowest MAE; a boosted model must beat the best linear one by ≥ 1 %), one forward test on 2025, leave-one-circuit-out over 2023–2025; baselines B0 (flat) and B1 (Milestone 7 global linear). Intervals: per-horizon-bucket error quantiles from inner race-grouped folds (split-conformal style), scored on races used for neither fitting nor calibration. Horizon buckets 1–5, 6–10, 11–20, 21–30, 31+ (21+ was split after coverage was seen to fall with horizon inside it) |
| T4 | Model interface `DegradationModel` (`apex.models.protocols`): `stint_forecast` (expected change and intervals over the next laps) and `tyre_delta` (tyre age alone). Registry `ml.model_version` is the source of truth; artefacts are JSON (coefficients) under `data/models/`, with a hash checked on load; MLflow 3 logs runs to a local SQLite store under `data/mlflow/`. The registry receives the code version from the CLI because `apex.models` may not import ingestion |
| T5 | New dependencies: numpy, scikit-learn and MLflow (core). MLflow downgraded python-dateutil 4.0 → 2.9 (full test suite passes). Windows-only packages in `requirements-lock.txt` (pywin32, pywinpty) carry a `sys_platform == "win32"` marker so CI on Linux can install it |
| T6 | Fix found by the 2025 forward test: starts and restarts announced behind the safety car (no `SAFETY CAR DEPLOYED` in OpenF1) were derived as green, so laps behind the safety car passed the clean-lap filter (2025 Belgian GP laps 2–4, forecast errors of 50 s). Race-state rule `track_status_from_race_control` v2: `SESSION STARTED` after such an announcement means safety car; `ROLLING START`/`STANDING START` release the field. Feature set `lap` bumped to v2 (values change, columns do not); v1 files and the tyre v1 registration (trained on v1) are kept. Rows changed: 336 of 82,142 in 6 sessions |
| T7 | CI had failed since Milestone 5 on one test: on Linux `ru_maxrss` survives `exec` and the full test process peaks near 700 MB, so peak memory never rose. `peak_memory_bytes` now reads `VmHWM` from `/proc/self/status` on Linux (per-process, reset on `exec`), and the growth test runs in a child process. Verified by running the CI steps in a `python:3.13-slim` container against a throwaway Postgres 17 |
| P1 | M02 target: the next lap's time, predicted when the previous lap ends, for clean laps of dry races (the tyre model's laps). Inputs: the lap's as-of features and the car's earlier clean laps in the race (history columns are built with `shift(1)` only). An earlier lap's cleanliness is judged from race-control messages issued during that lap, all known by its end. Laps under a safety car and pit laps belong to the Milestone 10 models |
| P2 | M02 protocol, as T3: race-grouped CV on 2023–2024 (candidates: linear correction with race windows 3 and 5, boosted trees kept only if 1 % better), one forward test on 2025, leave-one-circuit-out; baselines persistence (B0) and persistence plus tyre model (B1). The tyre component is refitted inside every fold. Accuracy and calibration are reported for subgroups (traffic, clean air, first lap of a stint, first green lap after a neutralisation, race phase) |
| P3 | Predictive distribution: normalised split-conformal quantiles at 21 levels (0.025–0.975). A scale model regresses `log(|error| + 1 ms)` on known inputs (recent spread of the car's laps, first laps of a stint, after a neutralisation, traffic, opening laps); standardised errors from inner race-grouped folds give the quantiles. A 0.02 s floor was tried first: it biased the scale ratio between quiet and noisy laps (conditional coverage off by 2.5 points in a test), so the floor is the timing resolution |
| P4 | Pace advantage: the difference between two cars' tyre- and fuel-corrected pace (median of `y − m` over the last 3 clean laps), scored against the mean over each car's next 5 clean laps, for each car and the car ahead; baseline: the previous lap only. Conformal intervals from cross-validated pairs |
| P5 | Anomaly detector: CUSUM on lap times against the car's own corrected pace from 3 to 11 clean laps earlier, with a scale model fitted on those errors, not on the pace model's residuals: the pace model adapts within 2–3 laps, so in a first test a 1 s/lap loss was detected in only 16 % of cases. Thresholds are reported at several alarm rates on real races (1, 2 and 5 per 10 car-hours); alarms on real races cluster just before pit stops (tyre drop-off), so these rates bound false alarms from above. Pace and detector are trained by one command (`apex models pace train`) because the detector needs the pace model's out-of-sample errors; the detector records its pace version |
| P6 | Retirement causes: Jolpica's 2023–2025 results (already cached) give no cause for almost every retirement ("Retired"; 8 of about 70 in 2023 and none in 2024–2025 name one), so they were not loaded. Retirements are classified from stored race-control messages instead: `incident` when a message within a lap or two names the car and an incident, collision, crash or contact; otherwise `no_incident_message`, which is not a diagnosis |
| A1 | Pit loss is measured, not looked up: in-lap plus out-lap minus the field's median for the same two laps (cars that did not pit on either) minus twice the car's own pace offset on nearby green laps, from the timing tables 2018–2025. A stop is neutralised when either lap was run slowly by the whole field (median above 1.15 × the race's typical lap), inferred from lap times so all eight seasons count. Stops on lap 1, with a pit-lane time above 50 s (red flags, problems) or without enough reference laps are left out and counted. The estimate per circuit is a weighted median of per-race medians blended with the global value (the recency weight is selected; equal weights won on 2018–2024), so one wet race or a changed pit lane in one season does not dominate; neutralised stops cost a fitted fraction of the green loss; intervals are residual quantiles from leave-one-season-out fits per condition |
| A2 | SC/VSC hazard: one row per race lap that starts under green; event = race control deploys an SC or VSC on that lap (2023–2025, the seasons with messages; lap-time inference matched only 77 % of deployments, so it is not used as a label). Discrete-time logistic hazard on lap 1, race phase, laps since a neutralisation and rain, with an empirical-Bayes circuit offset (observed over expected deployments, 2 pseudo-events). Red flags and deployments during a neutralisation are counted, not modelled. The scheduled distance is the leader's final lap count |
| A3 | Overtaking: a car and the car directly ahead on the same lap within 3 s at the line, on a lap that is clean for both (dry races 2023–2025); outcome: order at the next line. Inputs known at the start of the lap: gap, DRS availability (gap < 1 s, lap 3+, not the first two laps after a neutralisation), a hinge for gaps under 0.5 s, corrected-pace difference (`r_race` of the pace data) and the tyre model's difference for the lap, with the tyre component refitted in every training split, and an empirical-Bayes circuit offset. The start (lap 1) model listed in §4 moves to Milestone 12, where grid and lap-1 positions are used |
| A4 | Weather and track: from the circuit station (one sample a minute), track temperature 5–30 minutes ahead (persistence or `T + a + b·ΔT₁₀ + c·(T − air)` per horizon, residual intervals) and rain at the station (climatology, a raining-now table, or a logistic on rain now, rain in the last 10 minutes, humidity and pressure change). No forecast source is used; onset (dry for 10 minutes) is scored separately because station data can hardly predict it |
| A5 | Selection and registration: pit loss chooses the recency weight by leave-one-season-out MAE on 2018–2024; overtaking by race-grouped CV log loss on 2023–2024; the SC/VSC hazard and weather models keep the declared candidate unless leave-one-season-out over 2023–2025 says it is worse than its baseline (three seasons leave no separate selection set). One command (`apex models aux train`) registers four `ml.model_version` rows (`pit_loss`, `safety_car`, `overtake`, `weather`), each skipped when unchanged. Migration 0009 lets `feature_set` be null for models built from the timing tables (pit loss, weather), whose data hash covers the timing rows they read. Interfaces: `PitLossPredictor`, `SafetyCarPredictor`, `OvertakePredictor`, `WeatherPredictor` in `apex.models.protocols` (named so they do not clash with the implementing classes) |
| M1 | Practice intelligence reads the timing tables (practice, qualifying and race laps with their stints and team), not the feature store, and leaves out wet sessions (≥ 5 % of laps on wet tyres, or a race where ≥ 3 drivers used them). Targets come from one robust fit per dry race on clean laps, `y = a[driver] + o[compound] + f·lap + w[compound]·tyre_age`: relative race pace is `a` minus the field median as a percentage of the race's median lap, and race wear is `w` (compounds run for ≥ 100 laps) |
| M2 | Every prior is built from sessions that start before the race: season form is an exponentially weighted mean (half-life 4 races) of the driver's earlier race paces, falling back to team-mates; qualifying gaps more than 3 % off the field median are unknown, not slow. Long runs: one tyre set, out-lap and cool-down laps dropped (slower than 1.10× the session's fastest lap), within ±2 % of the set's median, ≥ 5 laps. The band is around the run's median, not its fastest lap, because a push lap often precedes a race simulation on the same set; the rule is part of the training settings and of the saved model |
| M3 | Race-pace prior: a Huber-weighted linear model of form, qualifying gap and (candidate `full`) the FP2 long-run pace corrected for compound and tyre age and shrunk by `laps/(laps+10)`, with conformal intervals from inner event-grouped folds, split by whether the driver ran a long run. FP2 only: FP1 and FP3 long runs did not relate to race pace beyond qualifying and form. The kind is chosen by event-grouped CV MAE on 2023–2024: `full` (0.2589 s) did not beat qualifying plus form (0.2583 s), so v2 registers the latter. The FP2-only choice and the smaller term set were made while 2025 results were visible, so the 2025 comparison of `full` is optimistic; it does not affect the registered prior, which uses neither |
| M4 | Wear prior: per circuit and compound, earlier races shrunk to the compound median (2 pseudo-races), moved by a fitted weight times the event's practice wear deviation (long-run slope minus the race fuel trend, minus the compound's typical practice value, clipped to ±0.15 s/lap). Practice slopes are biased high and about five times as spread as race wear, so only the deviation is used. The weight and the interval bounds are fitted against leave-one-race-out baselines. Compound offsets come from circuit history only |
| M5 | Validation and registration: pace by event-grouped CV on 2023–2024, a forward test on 2025 and leave-one-circuit-out; wear by leave-one-season-out and the forward test, plus race stint forecasts with the predicted wear. One `ml.model_version` row `practice` (no feature set) holds both priors and the run correction; `apex practice priors --event` prints a weekend's priors. Interface: `PracticePriorPredictor` with `WeekendPriors`, `DriverPacePrior` and `CompoundPrior`. v1 used a long-run band around each set's fastest lap and was superseded the same day by v2 (M2) |
| S1 | Simulator inputs known before the race: the OpenF1 starting grid (keyed to qualifying; whether grid penalties are applied is not documented), pole time (fastest qualifying lap of the grid), practice priors, season form and the scheduled distance (the winner's lap count, so red-flag-shortened races run at their shortened length). Actual strategies come from stints and pit stops: the start compound, then each stop's in-lap with the compound of the stint that follows; unknown or wet compounds keep the previous compound |
| S2 | Start model: lap-1 position from the grid. Candidates grid (baseline), `bucket` (changes resampled within blocks of 4 grid slots) and `latent` (`(1 − w)·grid + w·form rank + N(0, s·(1 + k·(grid − 1)/(n − 1)))`, ranked); fitted by grid search on RPS, chosen by race-grouped CV RPS on 2023–2024, forward test on 2025. Lap-1 retirement is the share of starters without a lap-1 position. Registered as `start` (no feature set); interface `StartPredictor` |
| S3 | Engine: arrays `(iterations, cars)` advanced lap by lap (A8). Lap time `base·(1 + pace/100) + offset[c] + wear[c]·(age − ref_age) + fuel·(lap − ref_lap) + noise`, base = pole × the race-median/pole ratio of history; car pace and compound wear drawn once per iteration (epistemic), noise per lap. Passing in the start-of-lap order with the overtaking curve (`PassCurve`, exported by the overtaking model); otherwise held 0.4 s behind. Under SC the field compresses to 0.8 s a place; under VSC gaps hold; neutralised laps use measured lap-time factors. SC/VSC deployment on every green lap including lap 1, with the hazard model's restart effect; lengths drawn from history. Constant retirement rate per lap. Named random streams per component for common random numbers; deterministic mode sets every draw to its centre |
| S4 | Calibration from the training seasons (`calibrate`): race-median/pole ratio, lap-1 time ratio and gaps by position, lap noise (robust SD of lap-to-lap changes / √2), reference tyre age and lap, SC/VSC lengths and lap factors, retirement rate, and the circuit's most common dry plan among finishers (stop laps as medians of race-distance fractions; global plan as fallback) with the spread of real stop laps around it |
| S5 | Validation: reproduce the test season with every component refitted on the training seasons, in two settings (known strategies; every car on the circuit's usual plan, stop laps jittered by the calibrated spread). Metrics: RPS, MAE of the median position, Spearman per race, randomised-PIT coverage at 50/80 %, Brier for win/podium/top 10, SC calibration, winner time. Baselines: grid order and pace-prior order, each spread by the finish-minus-grid SD per grid slot. Targets declared in the plan; on 2025 all were met except pre-race 50 % coverage (44.4 %). Four fixes (lap-1 deployments, measured neutral-lap factors, PIT coverage, stop-lap jitter) were made after seeing 2025 results; the model card lists them. Figures were corrected after the engine fix (W3); see `docs/models/simulation.md` |
| S6 | The car-pace prior's interval is scaled by a factor chosen across the training seasons (each reproduced with components fitted on the others) by mean RPS with known strategies, from 0.25 / 0.5 / 0.75 / 1.0. 0.5 was chosen on 2023–2024 (mean RPS 0.1019, against 0.1021 for 0.75 and 0.1023 for 0.25); it replaces 0.25, chosen on 2024 alone. `apex simulate race` uses that value (`PACE_SD_SCALE`) unless `--pace-sd-scale` is given |
| S7 | Runs: `apex simulate race` uses the latest registered models and a calibration on the seasons before the event, and stores a `strategy.scenario` (PREDICTED for assumed strategies, ACTUAL for real ones) plus a `strategy.simulation_run` (engine version, model versions, seed, iterations, SHA-256 of the full setup, assumptions, per-car summary). Assumptions record that registered models may include the event's season |
| S8 | Behind a safety car the simulator can close the field up lap by lap (`RaceSetup.sc_closing`, shares of the excess gap left per safety-car lap, `GRADUAL_CLOSING` measured on 2023–2024); the race state then counts the safety-car laps already run. **Off by default** (`SC_CLOSING = ()`): it missed two of seven targets frozen before scoring. With it off every number is identical, so the engine version stays 2 (Milestone 33) |
| S9 | The age of a newly fitted set on its out-lap is a setting (`RaceSetup.new_set_age`). 0 is the count of the lap data and the tyre model; **1 stays the default** (`NEW_SET_AGE`), because advice with 0 lost points in replays, a target frozen before scoring. Engine version stays 2 (Milestone 35). Retested with the rule of X10 in Milestone 37, again not adopted |
| S10 | The overtaking model can take the difference in tyre age between the two cars (`OvertakeModel.freshness`, `PassCurve.fresher` and `older`). **Off by default** (`FRESHNESS = False`): it missed one target frozen before scoring, the changes of mind. With it off every number is identical; `overtake` v2 and engine version 2 stay (Milestone 38) |
| S11 | A race state says whether the safety car or VSC has just come out (`RaceState.neutral_first`), and rivals then use the stop policy's chances for a first neutralised lap. **On** (`NEUTRAL_FIRST = True`), simulator engine version 3; end-of-lap decisions are identical (Milestone 40) |
| W1 | Mid-race start: the engine takes an optional `RaceState` (race times, tyre ages, stops, neutralisation) and runs from the next lap; pre-race behaviour is unchanged. Backtests build it from the as-of feature store (`snapshot_from_features`); live mode will build the same object from the race-state engine. Lapped cars' times are estimated and flagged; a neutralisation in progress is assumed to last one more lap |
| W2 | Mid-race pace and tyres: pace is the median of `y − m` over the last clean laps, where `m` is M01's tyre curve, which also predicts future laps. The window is chosen from 3/5/8/12/20 laps by 10-lap-ahead MAE. The drawn spread is the car-specific part of that error; the field-wide part does not change the order. Estimates are shrunk by `n/(n+3)`, and below 3 clean laps the field median is used. Stop-to-stop variation is the within-race spread of pit-lane times, not the circuit-loss interval |
| W3 | Engine version 2: a car in the pit lane no longer counts as the slowest car ahead when on-track order is resolved. Found on 2024 undercuts; it also changes Milestone 12, whose published numbers were re-run and corrected |
| W4 | Rival response: an attempt is a stop from directly behind a car within 5 s, both on the lead lap, in a dry race; the response is the defender pitting on the next lap. Candidates: historical rate, ridge logistic on gap, tyre ages, race left, compound and stops; chosen by race-grouped CV log loss on 2023–2024, forward test on 2025. Registered as `response` without a feature set |
| W5 | Windows: the focus car's candidate stop laps are simulated with common random numbers; an undercut is the cover and stay outcomes weighted by the response model, an overcut has the rival stopping first. A window is the laps with P(ahead) ≥ 0.5. Undercut laps end before the rival's planned stop; assumed plans are the circuit's usual plan, with overdue stops 5 laps ahead (the 2023–2024 median) |
| W6 | Backtest: green, labelled 2025 undercut attempts, every component fitted on 2023–2024, two settings (real later stops known; response and plans predicted), against the historical rate and a gap-only logistic. ECE is reported with its noise floor for the sample size. Results and missed targets are in `docs/models/pit_windows.md` |
| W7 | `apex strategy windows` stores every evaluated window in `strategy.pit_window` (migration 0011) with model and engine versions, settings, assumptions and the cutoff time of its inputs. The evaluation is shared with replay and live mode, which will supply snapshots from the race-state engine |
| W8 | Window calibration: undercut P(ahead) is corrected by a ridge logistic on its log-odds (clipped to 0.005–0.995) and the gap, fitted on 2023–2024 attempts scored by models of the other season, with a positive slope required. Registered as `window_calibration`; `LapOption` and `options` keep the raw value. Windows use the corrected value. Overcuts stay raw: there are no labelled ones. On 2025 it beats the historical rate and is 0.0036 Brier worse than the gap logistic (limit 0.005; v1 missed it before the Milestone 14 data fixes) |
| X1 | Stop policy: per car-lap, the chance of a stop and the tyre fitted. Candidates: stop rate per track status, ridge logistic on tyre, age, stops made, two-compound rule, race left, status (first lap of a neutralisation separately) and cover of the car behind; chosen by race-grouped CV log loss on 2023–2024, forward test on 2025. Circuit terms were tried and dropped. Races without pit records are left out. Registered as `stop_policy`; interface `StopCurve` |
| X2 | Engine: cars may follow the stop policy instead of a plan; planned stops are brought forward only under a neutralisation deployed during the simulation; known neutralisations and retirements can be replayed; several plans of one car can run in one call with the same draws. Results without these settings are unchanged (engine version stays 2) |
| X3 | Optimiser: up to two more stops, stint limits 20/42/55 laps (soft limit chosen from 12/20/30 on 2023–2024), pre-selection by closed-form time, then successive halving with common random numbers. Objective: expected points minus 0.05 per place, optionally mixed with the mean of the worst 20 %. Plans within two standard errors are ties. Only the next action is meant to be carried out |
| X4 | Sensitivity: the best three plans under ten changed assumptions (pit loss ±10 %, tyre wear ±25 %, own pace ± its spread, safety cars none or doubled, overtaking easier or harder); reported as the points lost and whether the choice changes beyond noise |
| X5 | Evaluation: mid-race forecasts against the running order, and decisions played out in a replay world (real rival stops, neutralisations and retirements; parameters fitted on the test season) against the usual plan and the teams' real stops, with whole races resampled. Outcomes are HYPOTHETICAL. All declared targets were met on 2025; the gain over the teams comes from three races where the replay is unrealistic. See `docs/models/strategy_optimiser.md` |
| X6 | `apex strategy optimise` stores each decision in `strategy.strategy_evaluation` (migration 0012) with alternatives, sensitivity, versions, assumptions and input cutoff. Wet-tyre laps and red flags are declined |
| X7 | Real stops: stops on consecutive laps count once (drives through the pit lane behind a safety car are recorded as stops); races without pit records take stops from the stints, flagged `inferred`; a car in the pit lane at a snapshot has its stop counted and the rest of its time loss added. Milestones 12 and 13 were evaluated again. The feature store still held "no stop" for the first six races of 2023 (fixed by X8) |
| X8 | Feature set `lap` v3 (2026-12-15, approved): a session without pit records is missing data. Its in-lap labels and stop counts are inferred from OpenF1's out-lap flags and marked `pit_source = inferred`; a car's last lap has no in-lap label there, and unknown is not clean. Elsewhere the rule finds 2,316 of 2,319 recorded stops and no false ones. Affected: the first six races of 2023 and the sprint 2023-04-S (69 in-laps had passed as clean), plus the last laps of six sprints without stops. Stop and undercut models keep to `recorded` races. `tyre` v3, `pace` v2 and `anomaly` v2 are trained on it; accuracy is unchanged. `overtake` v1 also used the affected laps and was not retrained. Of the Milestone 12–14 evaluations only the 2023–2024 decisions were run again: the soft limit of 20 laps (X3) stands |
| X9 | Early stints (2026-12-17, approved): in nine races OpenF1 dates 426 stints one lap early, on the in-lap, so stored history and features showed the new tyre before the stop. One rule (`apex.domain.stints`) for stored history, live mode and direct reads: a car's later stints are matched in order to its proven out-laps and may move one lap later. `timing.stint` keeps the source's values; corrected events carry `stint_lap_corrected`. 86 stints that fit no out-lap stay as they are and are reported. Races and sprints only. Event generator version 3 (version 2 backed up), feature set `lap` v4. Retrained with unchanged specifications: `tyre` v4, `pace` v3, `anomaly` v3, `stop_policy` v2, `response` v2, `overtake` v2, `practice` v3, `window_calibration` v5. Accuracy is practically unchanged; stop forecasts improve by 2–3 % in log loss. The Milestone 13 and 14 tests were run again; those of Milestones 12 and 15–19 were not |
| X10 | No extra stop without a clear gain (Milestone 36): a plan with more stops than the best one with fewer is chosen only if better by more than two standard errors (`OptimiserConfig.extra_stop_z`). The best plan with fewer stops always reaches the last round. Off for team decisions, not scored there. `OPTIMISER_VERSION` 3 |
| X11 | A plan may take one extra stop under a new safety car or VSC (`OptimiserConfig.cheap_stops`, `NeutralRule.yields`). **Off by default** (`CHEAP_STOPS = ()`): it missed its targets frozen before scoring. `OPTIMISER_VERSION` stays 3 (Milestone 38). Too slow for live advice in Milestone 43, so again not adopted |
| X12 | Advice can be judged by a replay in which today's planner decides again when a new safety car or VSC comes out (`DecisionConfig.replan`, `apex.strategy.replanning`), for every plan compared. Evaluation only, off by default so that earlier figures stay reproducible. Judged with it, cheap stops (X11) missed one target and stay off (Milestone 39) |
| X13 | The stop policy can give tyres at most five laps old their own chance on the first lap of a safety car or VSC (`StopPolicy.new_set`). **Off by default** (`NEW_SET = False`): it missed one target frozen before scoring, the forecast of later neutralised laps. `stop_policy` v3 stays the default (Milestone 41). Removed in Milestone 42, which tries a correction on top of the unchanged policy (X14) |
| X14 | The stop policy shifts its log-odds on the first lap of a safety car, one value for tyres at most five laps old and one for older ones, fitted after and on top of the unchanged policy, so no other lap changes (`StopPolicy.sc_shift`). A group without both stops and non-stops is not shifted. **On** (`SC_SHIFT = True`): every target frozen before scoring was met. Registered as `stop_policy` v4 on the rows of v3 and loaded by default; v3 can still be loaded (Milestone 42) |
| C1 | Penalties are read from the stewards' race-control messages into `PenaltyIssued` and `PenaltyServed` events (event generator version 2, all sessions rebuilt, version 1 backed up). Wording that names a penalty but cannot be read is a finding, never a guess. Before 2025 the source never says whether a penalty was served: unknown |
| C2 | Rival stop forecast: the stop policy rolled forward to the flag with safety-car chances, and shifted by the green-flag stops of the race so far (10 pseudo-stops; laps the whole field has completed). Learning from the season and team habits were tried on 2023–2024 and dropped |
| C3 | Traffic and battles are fixed rules on the gaps of the last three green laps, not a model: no labels exist. Air limits 1 s and 2 s as in the tyre model; a battle is the same car within 1 s on every lap |
| C4 | A profile has separate types for facts, inferences, predictions and unknowns. Facts are observed only: assumptions that the race snapshot makes for the simulator are left empty. Pace-loss alarms never name a cause |
| C5 | `apex competitors show` stores profiles in `strategy.competitor_profile` (migration 0013), one JSON column per kind of statement, with versions, assumptions and input cutoff. Wet-tyre laps and red flags are declined |
| C6 | The C2 forecast is used in profiles only. In the optimiser it changed nothing on 2023–2024. In pit windows it was better on 2023–2024 but missed its 2025 test (corrected Brier 0.209 against 0.201), so windows keep the circuit's usual plan. `window_calibration` v3 belongs to that experiment; v4 equals v2. See `docs/models/competitors.md` |
| T1 | Double stops: the gap between two teammates' pit exits is at least 7.0 s when they stop on one lap (one parameter, fitted on 66 pairs of 2023–2024 by absolute error). Pit-lane time alone hides the cost, because the second car is held back on track. Engine setting `double_stop_s` with `CarSetup.team`, off by default; results without it are unchanged (engine version stays 2) |
| T2 | Team optimiser: both cars' separate M05 decisions, every combination of their best plans plus immediate stops delayed by one or two laps, simulated with common random numbers. Objective: the sum of both cars' points minus 0.05 per place, optionally weighted per driver (off by default). Neither car may lose more than 0.5 objective points against the separate pair. The joint pair is recommended only if its gain exceeds two standard errors |
| T3 | Evaluation: joint against separate plans in the replay world of X5, every team with both cars at the finish. 2023–2024 crosswise for the design, 2025 once: +0.042 team points per decision [0.017, 0.070]. Most of it separates later stops; 13 of 569 decisions change the next lap. Outcomes are HYPOTHETICAL. See `docs/models/team.md` |
| T4 | Championship standings before a race are added up from stored race and sprint results, so later disqualifications are already in them. Context only, unless the user favours a driver |
| T5 | `apex strategy team` stores each decision in `strategy.team_evaluation` (migration 0014) with both cars' cost or gain, the pairs compared, sensitivity, standings, versions, assumptions and input cutoff. The database refuses a row that breaks its own driver limit. Team orders, position swaps and the tow between teammates are not modelled |
| T6 | The 2025 run took 10.9 s per decision against a limit of 10 s. The engine's overtaking step was then vectorised. A repeat gave 569 identical decisions at 8.3 s; the miss stays on record |
| R1 | Decisions are taken when our car crosses the line, not when the whole field has finished the lap (a median of 40 s later). Cars not yet at the line are carried forward from their last crossing: same gap to the leader but at least the time already passed, same tyres one lap older, stopping if they entered the pits. They are named and their times marked as estimated. Results of Milestones 13–16 keep the full-field picture. Same code for replay and live (`RaceFeed`, `snapshot_on_time`) |
| R2 | Evaluation of R1 in the replay world of X5: the advice *in force* (last recalculation at least 20 s before our next crossing) against a full-field decision. 2023–2024: +0.013 points per decision [−0.004, 0.035]; 2025 once: +0.003 [−0.034, 0.033]; limit −0.05. The first version scored only the advice at the line and missed the limit on 2023 (−0.19), because safety cars appeared while the other side waited; corrected before 2025 was run. Without recalculating: −0.075 and −0.108 |
| R3 | `Recommendation` holds the eleven items of CLAUDE.md §11. A part without a value needs a reason or the record cannot be created. A moment without advice gives a withheld record with its reason. `content_sha256` covers advice and grounds, not run or storage time |
| R4 | Advice is recalculated on each lap of our car (a team: its first car), on changes between green, VSC, safety car and red, on stops within two places, and on penalties for this car or within two places. Events between laps are collected for 2 s of race time |
| R5 | `RaceReplay` controls playback (pause, resume, speed, jump; going back rebuilds from the start) and only decides when events are delivered. The adviser never sees playback, so results cannot depend on it. Mode is always `replay` |
| R6 | Stored advice is append-only: a database trigger refuses updates. `recommendation_audit` (same migration 0015) records whether the inputs changed (`inputs_sha256` over every event known then, since the state hash alone misses corrected earlier laps) or were incomplete, and what the car really did. Live data corrections will use the same check |
| R7 | What-if plans are simulated next to the recommended plan from the same race state with the same random draws, labelled HYPOTHETICAL and not stored |
| R8 | Replay checks on four 2025 races: 156 of 156 records identical on a second replay with pause, other speed and jump; 41 of 41 identical without later events; all complete. Typical time 2.9 s per car and 6–8 s per team, slowest 5.3 s and 10.2 s against limits of 5 and 10 s: a narrow miss. Rival profiles run in a second process beside the decision |
| L1 | Live records become events through the same function as the stored history (`events_from_rows`), so both modes cannot drift apart |
| L2 | The newest version of a record wins by OpenF1's message number, not by arrival. A message never turns a known value into an unknown one. A REST answer replaces everything received before it was asked for |
| L3 | `LiveFeed` goes back to the last checkpoint before a late or corrected event and applies the events again in replay order. Its result equals a replay of the same events |
| L4 | `LiveSession` has no clock of its own: time is an input, so live, simulated and recorded runs use the same code. Everything is fetched after each connection and every two minutes; provable gaps after 10 s (a stop: 60 s), then every 30 s, at most 10 times |
| L5 | The feed is rated every second. Advice is withheld with the reason while the connection is down or catching up, when the feed or all laps are silent, and when our own car's data are missing. A silent car is reported, not declared out |
| L6 | Every input is recorded with its time of receipt before it is used (local files, never in Git) and can be played back as REPLAY. `live.live_run` and `live.live_event` (migration 0016) keep the runs and every version of their events; they are not mixed with `live.event_log` |
| L7 | MQTT with `paho-mqtt`. Only `mqtt.openf1.org` over TLS is labelled LIVE, the login is never sent unencrypted, and `apex live run` refuses a session outside its live window. No option points it at another server |
| L8 | Fault tests with stored races, always SIMULATED; 2023–2024 for the design, 2025 once. Every recoverable fault gives the identical race in all 70 races. Unrecoverable records reported: 882 of 882 and 506 of 511 (target all: missed). See `docs/architecture/live_mode.md` |
| L9 | A live or simulated feed goes on while the database cannot be reached: writes are kept, tried again every 5 s, and waited for up to 2 minutes at the end; writing twice is harmless. A replay still stops. Impossible values are refused and counted (Milestone 38). See `docs/architecture/live_mode.md` |
| V1 | Advice is calculated beside the running race from a frozen copy, so the race picture never waits. A newer lap, a change of track status or a correction drops the calculation and starts it again |
| V2 | Stored advice never changes. Its history (in force, replaced, followed, expired, withdrawn) is a list in `live.advice_status` (migration 0017) |
| V3 | The *call* (stop next lap for a given tyre, or stay out) is held unless another is better by 0.05 points and 2 standard errors on the same random draws. Later stops always come from fresh plans. Chosen on 2023–2024 |
| V4 | The same listener, desk and alert code serves replay, simulation and live; how long a calculation takes is an input (fixed, as measured, or beside the race), so runs with a fixed time are reproducible. Cars projected to the same time are ordered by `driver_id`; before, their order was random |
| V5 | Alerts state urgency, reason, end and basis (fact, prediction, data) and are stored in `live.alert`. Undercut threats are off by default because they failed on 2025 |
| V6 | Steadiness, delay and undercut alerts are scored on seasons not trained on: 2023–2024 for the design, 2025 once. Every variant shares one set of simulations, and costs are simulated in the replay world |
| V7 | Timing is measured with one race alone on the machine; repeatability with a fixed calculation time and a bad feed |
| V8 | 2025, run once after the freeze: steadiness, delay, waiting time, alert volume and repeatability met; undercut alerts missed (0.68 times the usual rate, target 1.5). See `docs/architecture/live_strategy.md` |
| U1 | Data never travels without a label (LIVE, DELAYED, REPLAY, SIMULATED, HISTORICAL, SYSTEM) and its age. The label is worked out from the stored run and the clock; nobody can pass it in. The dashboard refuses unlabelled answers |
| U2 | What people see is one stored picture per run (`live.run_board`, migration 0018), overwritten at most twice a second. Live runs of the command line and runs of the dashboard are therefore shown alike, and restarting the API or the dashboard loses nothing |
| U3 | One module (`apex.streaming.advised_run`) runs replays, simulations and live sessions for the command line and the API. Replays are stored as runs too |
| U4 | The API starts each run in a process of its own, one at a time, and controls it through a pipe. When the API is gone the run ends as interrupted. Live sessions cannot be started through it: the OpenF1 login stays on the command line |
| U5 | Streamlit for the dashboard, asking the API once a second. It imports none of the engine's layers (import contract) and calculates nothing. Since 2026-12-26 one race screen replaces the pages Race, Why, Rivals and Replay (`docs/architecture/dashboard.md`) |
| U6 | No login, so localhost only: ports bound to 127.0.0.1, known host names, no access for other web pages. One Docker image for migration, API, dashboard and command line; the dashboard gets no database password |
| U7 | Advice uses two threads instead of four, and processes started by APEX use one thread per numerical library: in containers the wait for a car falls from 11.3 s to 8.3 s (95 %), with identical advice. Both setups still miss the 5 s target in the first laps of a race; without containers the typical wait is 1.5 s shorter |
| N1 | A new season is checked race by race: each race is predicted from earlier seasons and, for an adapted model, the new season's earlier races (`apex season models`, `strategy`, `drift`). Ways compared: unchanged, refitted, refitted with each new race counted 3 or 10 times, and the old model corrected by its mean error. The first races choose the way (rule fixed on 2025); the design is then frozen in writing with a hash of the code, and the later races are scored once |
| N2 | What is registered follows the frozen rules: an adapted model only if its loss on the final races is not higher than the old model's, and the planner's models only if the planner with them is no worse (forecast error at most 1 % higher, advice at most 0.05 points lower). `apex season register` applies both rules to the two reports. 2026: pace, safety car, start and practice wear adapted; the rest keep their versions |
| N3 | 2026 data faults are fixed at the source, not in the models: the race-control wordings that change the track status are kept in one module, an unknown wording is reported, restarts hold the safety-car status for 3 minutes, and a stop whose lap contradicts its time is moved to the lap its time proves and reported. Lap features version 5. A tie between two track statuses goes to the latest one, so repeated runs are identical |
| N4 | Milestone 22 diagnosis: on 2026 races 12–23 the advice lost to the usual plan at the start of a safety car or VSC, because a neutralised stop was assumed to cost 0.73 of a green one (2026: 0.95 under a safety car). Split factors were compared on 2023–2024 under a frozen rule and not chosen; the pit-loss model and the planner are unchanged. **Weakened 2026-12-18:** the 0.95 rests largely on stops that cannot be measured reliably (0.71 on the others), see `docs/models/neutral-share.md` §4 |
| N5 | The pit-loss model can fit a share each for a safety car and a VSC (`split`, stops typed from the lap features, 2023 on; a kind without stops keeps the common share), and the simulator and optimiser use the VSC share under a VSC (`RaceSetup.pit_vsc_factor`). With a one-factor model both shares are equal, so registered models behave as before |
| N6 | The circuit's usual plan, the yardstick of the advice, meets the two-compound rule: a car that still needs a second dry compound gets one at its last planned stop, or at the plan's last stop lap (3 laps on if passed). Applied to every planner; on 2026 races 12–23 it moved the advice from −0.11 to −0.04 points per decision |
| N7 | Before each race the neutralised share may be blended with the median share of the season's earlier neutralised stops, the fitted share counting as `k` stops (`PitLossModel.with_season`, families `pit_loss_k*`, `apex season share`). Not chosen on 2019–2022; registered models are unchanged |
| N8 | A check of the neutralised share counts only races with a neutralised stop, and scores the mean error of those stops, so races where every variant must tie do not decide it |
| N9 | A neutralised stop can be measured against cars that started a lap at the same moment (`apex.models.stop_moment`). Not adopted: it did not beat the present measurement on races with a known loss, so every model keeps `stop_losses` as it was |
| N10 | A change of how a loss is measured is judged on generated races whose true loss is known (`apex season stop-check`), never by the error on real stops, because the measurement also sets what counts as true. The race simulator is not used for this: it neutralises one lap number for all cars at once |
| N11 | The stint limits are a setting of the optimiser (`OptimiserConfig.stint_limits`); the default stays 20/42/55 (X3). Limits learned from real stints were not adopted: the soft limit mainly guards against a wrong estimate of soft wear, which no stint length can do in every season |
| N12 | Stint limits are judged in a replay world whose tyre curve is corrected with the judged season's own lap times on tyres older than 15 laps (`apex.strategy.limit_eval`) |
| N13 | The planner's tyre curve stays fitted on earlier seasons. Refits with the season's races (counted 1, 3 or 10 times) and a corrected wear rate do not predict the next race's wear better (`apex season wear`): wear differs more between races than between seasons |
| N14 | The stop forecast stays as it is. Corrections of its chances and separate terms for first neutralised laps do not improve 2023–2024 (`apex competitors stop-versions`). Its overconfidence on 2025 comes mostly from Belgium and Miami, whose tyre data are faulty |
| N15 | The two-compound rule is read from the compounds a car completed a lap on, lap 1 included (race state v2, lap features v7). A new compound without a pit stop makes a tyre history doubtful: such cars are left out of the stop rows rather than guessed. The stop forecast gets no close-racing terms: they did not improve 2023–2024 |
| Q1 | A ghost shows three timelines: Reality (historical), Baseline (the car's real stops, simulated) and Ghost (the plan asked about, simulated). The effect of a plan is Ghost against Baseline on the same random draws; Reality only judges the simulator. Scenarios are only ever added: a revision is a new scenario naming its parent, and calculating again adds a result (`strategy.ghost_scenario`, `strategy.ghost_result`, migration 0020; updates refused as in 0015) |
| Q2 | Two worlds: `hindsight` (default; rivals' real stops, real safety cars and retirements, as in X5) and `as_known_then` (the advice world). A schedule of what was known at a later moment is left to live ghosts (Milestone 33) |
| Q3 | The race simulator can keep each car's stops, tyre age and compound per lap (`trace`). Without it every number is unchanged, so the engine version stays 2 |
| Q4 | `apex.ghost` is a layer between `apex.recommendation` and `apex.intelligence`. The API calculates nothing itself: ghosts are calculated in one worker process (`apex.streaming.ghost_jobs`) that keeps the last two races read |
| Q5 | Rivals (real stops or stop policy) and neutralisations (real or drawn) are separate settings of a ghost; Q2's two worlds are two of the four combinations, `rivals_react` and `drawn_neutralisations` are the others (migration 0021) |
| Q6 | A ghost's interventions (a stop placed against a named rival, a stop that depends on a safety car, the teammate's stops and a team order) are stored with the scenario (`interventions`, format 2). A rival's reply to an undercut is weighted by the rival-response model as in the pit-window module; a team order's cost (0.5 s) is an explicit assumption, as no data measure it |
| Q7 | Stops that depend on a safety car (`NeutralRule`) and team orders (`TeamOrder`) are options of the race simulator. A setup without them gives every number as before, so the engine version stays 2 |
| Q8 | Ghosts of one moment are compared on the same simulated races and ranked by expected points; robustness reuses the optimiser's changed assumptions. Comparisons are not stored. Replay's what-if (R7) runs on the ghost code from the run's own state, with the recommended plan as Baseline |
| Q9 | One worker process calculates ghosts over a pipe instead of a process pool, so a job that takes too long (180 s) can be ended with its process and a dead worker replaced. A ghost that needs more than 1,500 MB is refused |
| Q10 | A ghost carries its record on real races (`trust`). Corrections never replace a simulated number; the finishing-range correction (`finish_range` in the model registry) is shown beside it, only in the world where it met its frozen targets |
| Q11 | A followed ghost is the real car plus a time difference per simulated race. Each lap adds the simulated ghost lap minus the simulated real lap (same draws, same known stops and safety cars); a real stop the ghost did not make is replaced by a simulated lap placed among the rivals' real times. The forecast starts from there through `RaceSetup.start_shift_s`; without it every simulated number is as before, so the engine version stays 2 |
| Q12 | A run takes requests for followed ghosts from `live.ghost_follow` (migration 0022), whoever started the run; only starting and ending a ghost can be asked. The run updates at most three, in a process of their own, the newest lap only. Off unless `APEX_FOLLOW_GHOSTS=true`, because the method missed one of its frozen targets |
| D6 | `PoliteHttpClient` honours `Retry-After` on 429 and backs off on 5xx. Jolpica throttled a 4 requests/second client about once per season in the first real run, so retries are normal operation, not errors |
| D3 | A native PostgreSQL server already listens on host port 5432 on the development machine; the APEX container maps to **5433** locally via `.env`. The native server is not used or modified |
