# Data dictionary: `strategy` schema (migration 0010)

Milestone 12. Simulated races are stored separately from what happened, labelled
by what their strategies describe (CLAUDE.md section 9: predicted, actual and
hypothetical outcomes are never mixed). Written by `apex simulate race`; see
[`docs/models/simulation.md`](../models/simulation.md).

## `strategy.scenario`

One set of strategies for one race.

| Column | Type | Meaning |
|---|---|---|
| `scenario_id` | uuid | PK |
| `event_id` | text | Race (FK to `ref.event`) |
| `kind` | text | `ACTUAL`: the strategies the cars really used (known only after the race); `PREDICTED`: assumed before the race from earlier seasons (the circuit's most common plan); `HYPOTHETICAL`: a what-if chosen by the user (not written yet) |
| `name` | text | Readable label, e.g. `2025-05 assumed strategies` |
| `strategies` | jsonb | Per driver, the planned stints: `[[0, "medium"], [21, "hard"]]` = start on mediums, stop at the end of lap 21 for hards |
| `assumptions` | jsonb | Notes on how the scenario was built |
| `created_at` | timestamptz | When it was stored (UTC) |

## `strategy.simulation_run`

One simulation of a scenario.

| Column | Type | Meaning |
|---|---|---|
| `simulation_run_id` | uuid | PK |
| `scenario_id` | uuid | Scenario simulated (FK) |
| `engine_version` | smallint | Version of the race engine's logic (`apex.simulation.runs.ENGINE_VERSION`) |
| `model_versions` | jsonb | Component models used, e.g. `{"practice": "v2", "start": "v1", …, "calibration": "seasons 2023-2024"}` |
| `seed` | integer | Random seed; the same seed and setup reproduce the run exactly |
| `iterations` | integer | Monte Carlo iterations (1 when deterministic); at least 1 |
| `deterministic` | boolean | One run with every random element at its central value |
| `setup_sha256` | text | SHA-256 of the full simulation setup (every car, prior, calibration value and model parameter it used) |
| `assumptions` | jsonb | `strategies` (`actual`/`assumed`), `pace_sd_scale`, `calibration_seasons`, `models_may_include_event` (registered models may have been trained on seasons that include the race), `dry_race` |
| `summary` | jsonb | `cars`: per driver mean and median position, 10th/90th percentile, win, podium, top-10 and DNF probability, mean stops; `safety_cars_mean`, `vscs_mean` |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `started_at`, `finished_at` | timestamptz | Run times (UTC) |

The summary holds **simulated outcomes**, not results. Results stay in the timing
tables.
