# Data dictionary: `strategy` schema (migrations 0010–0012)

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

## `strategy.strategy_evaluation`

Migration 0012. One pit decision for one car at the end of a lap, with the
alternatives it was compared with. Written by `apex strategy optimise`; see
[`docs/models/strategy_optimiser.md`](../models/strategy_optimiser.md). Index on
`(event_id, lap, driver_id)`. Every outcome is **simulated**, not observed.

| Column | Type | Meaning |
|---|---|---|
| `strategy_evaluation_id` | uuid | PK |
| `event_id` | text | Race (FK to `ref.event`) |
| `lap` | smallint | The race state used: the end of this lap (1 or more) |
| `driver_id` | text | The car decided for (FK to `ref.driver`) |
| `position` | smallint | Its position then |
| `track_status` | text | `green`, `safety_car`, `vsc` or `vsc_ending` |
| `context` | jsonb | Situation labels, e.g. `["clean air", "late race"]` |
| `action` | text | The recommended next action in words |
| `next_stop_lap`, `next_compound` | smallint, text | The chosen plan's next stop; both null to stay out to the flag. Always after `lap` |
| `expected_points`, `expected_position` | double | Mean simulated points (25-18-15-12-10-8-6-4-2-1) and finishing position of the chosen plan |
| `p_gain`, `p_lose` | double | P(finishing ahead of / behind `position`), 0–1 |
| `worst_points` | double | Mean points over the worst 20 % of simulations |
| `tied_options` | smallint | Other finalists within two standard errors of the chosen plan |
| `options` | jsonb | Every plan of the last simulation round, best first: stops, score, points, position (mean, 10 %, 90 %), P(gain), P(lose), position after the stop, difference from the best with its standard error, tyre time and stop loss |
| `sensitivity` | jsonb | Per changed assumption: the best plan then, what the chosen plan would lose (`regret`), and whether the choice changes beyond noise (`flips`) |
| `model_versions` | jsonb | Models used, e.g. `{"stop_policy": "v1", …}` |
| `engine_version` | smallint | Race engine version (as in `simulation_run`) |
| `iterations`, `seed` | integer | Simulations per finalist (at least 1) and random seed |
| `assumptions` | jsonb | Optimiser version and settings, how rivals stop, calibration seasons, `models_may_include_event`, `red_flags_modelled` (false), `dry_only` (true), notes |
| `cutoff_utc` | timestamptz | Latest timing information in the race state. The car's own newly fitted compound is known to its team and is used on the lap of its stop |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `created_at` | timestamptz | When it was stored (UTC) |

## `strategy.competitor_profile`

Migration 0013. One rival of a focus car at the end of a lap. Written by
`apex competitors show`; see [`docs/models/competitors.md`](../models/competitors.md). Index
on `(event_id, lap, driver_id)`. Observations, conclusions and forecasts are in separate
columns and must not be mixed.

| Column | Type | Meaning |
|---|---|---|
| `competitor_profile_id` | uuid | PK |
| `event_id` | text | Race (FK to `ref.event`) |
| `lap` | smallint | The race state used: the end of this lap (1 or more) |
| `focus_driver_id`, `driver_id` | text | Our car and the rival (FK to `ref.driver`; never the same) |
| `position` | smallint | The rival's position then |
| `track_status` | text | `green`, `safety_car`, `vsc` or `vsc_ending` |
| `p_stop_5` | double | **Predicted** chance of a stop within 5 laps, repeated from `predictions` |
| `next_stop_lap` | smallint | **Predicted** median lap of the next stop *if one comes* (its chance is `any_stop` in `predictions`), always after `lap`; null when no stop is possible any more |
| `facts` | jsonb | Observed only: position, gap (s, positive = behind our car), interval, laps down, tyre, tyre age, stops, compounds used, in the pit lane, penalties. Null = not observed, e.g. the new tyre of a car in the pit lane or the gap of a lapped car |
| `inferences` | jsonb | Corrected pace against our car (s/lap, negative = faster) with its 80 % interval and clean laps, time lost to tyre age (s), traffic and battle, lap of a recent unusual pace loss (no cause given), estimated gap when none was measured |
| `predictions` | jsonb | Chance of a stop within 1, 3, 5 and 10 laps and before the flag, next stop lap with its 10–90 % range, next tyre, chance of covering our undercut, chances of an undercut either way (null outside 5 s, and when not green) |
| `unknown` | jsonb | What cannot be known and why: fuel load, engine mode, tyre sets left; whether a penalty was served (before 2025) |
| `model_versions` | jsonb | Models used |
| `assumptions` | jsonb | Profile version, pit-window settings, weight of the race so far (`race_offset_k`), calibration seasons, `models_may_include_event`, `dry_only`, notes |
| `cutoff_utc` | timestamptz | Latest information in the race state |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `created_at` | timestamptz | When it was stored (UTC) |

## `strategy.team_evaluation`

Migration 0014. One joint decision for the two cars of a team at the end of a lap. Written by
`apex strategy team`; see [`docs/models/team.md`](../models/team.md). Index on
`(event_id, lap, team_id)`. All points are **predicted**.

| Column | Type | Meaning |
|---|---|---|
| `team_evaluation_id` | uuid | PK |
| `event_id` | text | Race (FK to `ref.event`) |
| `lap` | smallint | The race state used: the end of this lap (1 or more) |
| `team_id` | text | Team (FK to `ref.team`) |
| `driver_1_id`, `driver_2_id` | text | The cars, the one ahead on the road first (FK to `ref.driver`) |
| `track_status` | text | `green`, `safety_car`, `vsc` or `vsc_ending` |
| `coordinated` | boolean | The recommendation differs from the two separate decisions |
| `kind` | text | `stop together`, `staggered`, `one stops` or `both stay out`, from the next stops |
| `action_1`, `action_2` | text | The recommended next action of each car in words |
| `team_points` | double | Mean simulated points of both cars |
| `gain`, `gain_se` | double | Team objective against the separate decisions, and its standard error; 0 when not coordinated |
| `change_1`, `change_2` | double | Each car's own objective against its separate decision (negative = it pays for the team); never below `-driver_limit` |
| `driver_limit` | double | Objective points one car may lose |
| `options` | jsonb | The pairs of the last simulation round, the chosen one first: both plans, points, positions, changes, gain, whether allowed |
| `sensitivity` | jsonb | Gain of the chosen pair under each changed assumption; empty when not coordinated |
| `championship` | jsonb | Before the race: races counted; points, place and gaps to the next and previous of the team and both drivers. Null = no result yet |
| `model_versions` | jsonb | Models used |
| `engine_version` | smallint | Race engine version (as in `simulation_run`) |
| `iterations`, `seed` | integer | Simulations per finalist (at least 1) and random seed |
| `assumptions` | jsonb | Team-optimiser version and settings, `double_stop_s`, how rivals stop, calibration seasons, `models_may_include_event`, `position_swaps_modelled` (false), `red_flags_modelled` (false), `dry_only` (true), notes |
| `cutoff_utc` | timestamptz | Latest information in the race state |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `created_at` | timestamptz | When it was stored (UTC) |
