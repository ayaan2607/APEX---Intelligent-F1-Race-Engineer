# Data dictionary: `strategy` schema (migrations 0010 and 0011)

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
| `engine_version` | smallint | Version of the race engine's logic (`apex.simulation.runs.ENGINE_VERSION`). 2 (Milestone 13): a car in the pit lane no longer holds up the cars behind it; compare runs only within one version |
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

## `strategy.pit_window`

Migration 0011. One undercut or overcut window of a focus car against one rival, as
evaluated at the end of a lap. Written by `apex strategy windows`; see
[`docs/models/pit_windows.md`](../models/pit_windows.md). Index on
`(event_id, lap, focus_driver_id)`.

| Column | Type | Meaning |
|---|---|---|
| `pit_window_id` | uuid | PK |
| `event_id` | text | Race (FK to `ref.event`) |
| `lap` | smallint | The race state used: the end of this lap (1 or more) |
| `focus_driver_id`, `rival_driver_id` | text | The car evaluated and the car ahead it is measured against (FKs to `ref.driver`; different) |
| `kind` | text | `undercut` (the focus car stops first) or `overcut` (the rival stops first) |
| `gap_s` | double | Gap to the rival at the end of `lap`, seconds |
| `earliest_lap`, `strongest_lap`, `latest_lap` | smallint | Laps where P(ending ahead) ≥ 0.5: first, highest P, last. All null when there is no window; always after `lap` and in order |
| `rival_plan_lap` | smallint | The rival's assumed stop lap (null: none) |
| `expected_gain_s` | double | At the strongest lap: expected change of the gap in the focus car's favour |
| `p_gain` | double | At the strongest lap: P(ending ahead), 0–1. Undercuts: corrected by the window calibration when `assumptions.p_gain_calibrated` is true. Rows with `window_engine_version` 1 are uncorrected |
| `traffic_risk` | double | At the strongest lap: P(rejoining within 1.5 s behind a slower car) |
| `response_probability` | double | At the strongest lap: P(the rival covers); null for an overcut |
| `response_risk` | double | At the strongest lap: P(ending ahead) lost to a cover, weighted by its chance; null for an overcut |
| `options` | jsonb | Every candidate lap with the numbers above, plus the raw simulated `p_gain_raw` (from evaluator version 2), `p_cover` and `p_stay` |
| `model_versions` | jsonb | Models used, e.g. `{"response": "v1", "race_pace": "fitted on 2023-2024", …}` |
| `engine_version` | smallint | Race engine version (as in `simulation_run`) |
| `iterations`, `seed` | integer | Simulations per scenario (at least 1) and random seed |
| `assumptions` | jsonb | Evaluator version and settings, how plans were assumed, `p_gain_calibrated`, calibration seasons, stop spread, `models_may_include_event`, `green_flag_only`, notes (estimated times, missing pace) |
| `cutoff_utc` | timestamptz | Latest information in the race state |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `created_at` | timestamptz | When it was stored (UTC) |
