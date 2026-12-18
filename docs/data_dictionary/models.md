# Data dictionary: models

Registered model versions and their artefacts (Milestones 8 to 12). Model cards with
results and limitations are in [`docs/models/`](../models/).

## `ml.model_version`

One row per registered version of a model. The same configuration, feature files and
code version are registered once (unique on `model_name`, `config_sha256`,
`training_data_sha256`, `code_version`); a rerun with nothing changed reports the
existing version.

| Column | Type | Meaning |
|---|---|---|
| `model_name` | text | Model: `tyre`, `pace`, `anomaly`, `pit_loss`, `safety_car`, `overtake`, `weather`, `practice`, `start`, `response`, `window_calibration` or `stop_policy` (PK) |
| `version` | smallint | 1, 2, … per model (PK) |
| `description` | text | What the model predicts and the chosen specification |
| `spec` | jsonb | Chosen model specification (e.g. `{"model": "circuit_linear", "ridge": 100000.0, "curvature": true}`) |
| `config` | jsonb | Evaluation and training settings (seasons, folds, candidates, seed). `pace`: `{"pace": …, "anomaly": …}` (both are built by one run); `anomaly`: its settings plus `pace_version`; auxiliary models: the settings of that model only |
| `config_sha256` | text | Hash of `config` |
| `feature_set`, `feature_set_version` | text, smallint | Feature set used (FK to `ml.feature_set`); both null for models built directly from the timing tables (`pit_loss`, `weather`, `practice`, `start`) and for `response` and `window_calibration` (built from undercut attempts in the feature store) and `stop_policy` (built from its race car-laps) |
| `training_data_sha256` | text | Hash of the inputs: the feature files' paths and SHA-256 hashes, and for auxiliary and practice models the content of the timing rows read (laps, pit stops, race-control messages, weather samples; practice, qualifying and race laps with stints and teams) |
| `training_files` | integer | Number of feature files (sessions) read; 0 for models built from the timing tables |
| `training_rows` | integer | Rows the final model was fitted on (after filtering): laps, stops, at-risk laps, pairs or weather origins; `practice`: driver-race rows plus race-compound wear rows |
| `metrics` | jsonb | `selection` (cross-validation of the chosen candidate), `forward` and `unseen_circuits` (chosen candidate and baselines): per horizon bucket for `tyre`, per subgroup for `pace` (which adds `advantage`); `anomaly`: `operating_points`. Auxiliary and practice models: `headline` (`metric`, `cv`, `test`, shown by `apex report models`) and their evaluation tables (see below) |
| `artefact_path` | text | Saved model, relative to `<data_dir>/models/` |
| `artefact_sha256` | text | Hash of the saved model; loading refuses a file that no longer matches |
| `companion_sha256` | jsonb | File name → SHA-256 of the files loaded beside the saved model (`booster.joblib` of boosted models); null when there are none. Loading refuses a changed or missing file, and a `booster.joblib` that is not listed. Versions registered before migration 0019 got theirs from `apex models record-hashes`, taking the files as they were then (2026-12-18) |
| `code_version` | text | Git commit of the code (`-dirty` when uncommitted changes were present) |
| `seed` | integer | Random seed |
| `mlflow_run_id` | text | Run in the local MLflow store (`<data_dir>/mlflow/`), if logged |
| `created_at` | timestamptz | When the version was registered (UTC) |

## Artefacts

`<data_dir>/models/<model>/v<version>/`:

* `model.json`: parameters (coefficients and their column names for linear models),
  calibrated interval bounds per horizon bucket, the specification and what it was
  trained on. Boosted models add `booster.joblib`.
* `evaluation.json`: the full evaluation report (every candidate's cross-validation
  table, the forward test, the unseen-circuit test, data counts and exclusions). For
  `pace` it also holds the calibration curve, the pace-advantage check and the
  anomaly detector's evaluation.
* `pace/v<N>/model.json`: the next-lap model (its embedded tyre model's
  coefficients, the correction coefficients), the scale model and standardised
  quantiles of the predictive distribution, and the pace-advantage bounds.
* `anomaly/v<N>/detector.json`: detector settings, scale model and threshold, and
  the `pace_version` it was calibrated with (use it only with that version).

* `pit_loss|safety_car|overtake|weather/v<N>/model.json`: `{"name", "version",
  "model"}` with the model's parameters (per-circuit losses and interval bounds;
  hazard and pass coefficients with their term names and circuit offsets;
  temperature and rain coefficients per horizon).
* `practice/v<N>/model.json`: `{"name", "version", "model"}` with `pace` (kind,
  terms, coefficients, interval bounds per group `longrun`/`no_longrun`), `wear`
  (compound medians, per-circuit wear and offsets, practice centres, weight, fuel
  trend, bounds), `reference` (compound offsets, wear and fuel trend used to correct
  long runs) and the long-run rule (`run_band`, `run_plausible`).
* `start/v<N>/model.json`: `{"name", "version", "model"}` with `kind`, `spread`,
  `slope`, `weight`, `retire_lap1`, `seed` and, for `bucket`, the lap-1 changes per
  block of grid slots.

Both are also logged to MLflow. `data/` is not committed.

## Tyre model metric tables

Each table has one row per horizon bucket (`1-5`, `6-10`, `11-20`, `21-30`, `31+`
laps after the forecast origin) and `all`:

| Field | Meaning |
|---|---|
| `n`, `stints` | Forecast laps and stints scored |
| `mae`, `rmse` | Mean absolute and root-mean-square error of the lap time, seconds |
| `bias` | Mean of actual − predicted (negative: laps faster than forecast) |
| `coverage_0.8`, `coverage_0.95` | Share of laps inside the 80 % / 95 % interval |
| `width_0.8`, `width_0.95` | Mean interval width, seconds |

## Pace model metric tables

One row per subgroup: `all`, `traffic_under_1s`, `clean_air`,
`first_lap_of_stint`, `after_neutralisation` (first green lap after a safety car,
virtual safety car or red flag), `laps_2_10`, `laps_11_40`, `laps_41_plus`:

| Field | Meaning |
|---|---|
| `n` | Laps scored |
| `mae`, `rmse`, `bias` | As for the tyre model (next-lap time, seconds) |
| `calibration_error` | Mean absolute gap between the share of laps at or below each predicted quantile and its level (21 levels, 0.025 to 0.975) |
| `quantile_score` | Mean pinball loss over the 21 levels, seconds (twice it approximates the CRPS) |
| `coverage_0.8`, `coverage_0.95` | Share of laps inside the central 80 % / 95 % interval |
| `width_0.8`, `width_0.95` | Mean interval width, seconds |

`advantage` (`selection`, `forward`): `n` car pairs (a car and the car ahead at the
same lap), `mae` of the predicted corrected-pace difference against the mean over
the next 5 clean laps, `baseline_mae` (previous lap only), `bias`, and coverage and
width of the 80 % / 95 % intervals.

## Anomaly detector operating points

One per target alarm rate (`target_alarms_per_10h`, per 10 car-hours of clean
running): `threshold`, the alarm rate it gives on the selection and test seasons,
`injection` (per injected loss in s/lap, `0.0` meaning none: `cars`, `detected`,
`detection_rate` within `detection_window` clean laps, `median_delay_laps`,
`alarms_before_onset`) and `retirements` (per cause, `incident` or
`no_incident_message`: retirements, those with scored laps, those with an alarm on
the last 10 scored laps; and `finisher_window_rate`, the chance of an alarm in 10
laps for cars that finished).

## Auxiliary model metrics

* `pit_loss`: rows per group (`all`, `green`, `neutralised`, `unseen_circuit`) with
  `n`, `mae`, `median_abs_error`, `bias` (actual − predicted, s) and
  `coverage_0.8`/`coverage_0.95`, for the leave-one-season-out fits (`selection`),
  the forward test (`forward`) and the global baseline (`baseline`).
* `safety_car`: per model, `per_lap` (groups `all`, `lap_1`, `later`, `rain`, `dry`:
  `n`, `events`, `log_loss`, `brier`, `event_rate`, `mean_prediction`), `reliability`
  (ten bins of the predictions) and `rest_of_race` (probability of at least one more
  deployment from 0, 25, 50 and 75 % distance, scored per race); `data` counts
  deployments, those during a neutralisation and red flags.
* `overtake`: `cv`, `forward`, `unseen_circuits` per model and group (`all`, `drs`,
  `gap_1_3s`, `faster_by_0.5s`): the probability fields above plus
  `average_precision` and `roc_auc`.
* `weather`: `temperature` (per split and kind, per horizon: `n`, `mae`, `bias`,
  coverage) and `rain` (per split and kind, per horizon: probability fields for `all`
  origins and `onset` origins, dry for the last 10 minutes).

## Practice model metrics

* `pace`: `cv`, `forward` and `unseen_circuits` per kind (`form`, `quali`, `full`),
  rows per group (`all`, `with_longrun`, `no_longrun`, `no_form`): `n`, `mae_s`,
  `mae_pct`, `bias_s` (actual − predicted), `coverage_0.8`/`coverage_0.95`, and for
  `all` the mean per-race Spearman correlation (`spearman_per_race`); `chosen`.
* `wear`: `leave_one_season_out` (per season) and `forward`, per kind (`circuit`,
  `blend`): `n`, `mae`, `bias` (s/lap), `with_practice`, `weight`, per-compound MAE
  and `stints` (race stint forecasts with the predicted wear: `laps`, `mae_s`);
  `summary` (mean over seasons) and `chosen`.

## Start model metrics

`cv` (race-grouped CV on the selection seasons) and `forward` (test seasons) of the
chosen kind, and `grid_cv` (the no-change baseline): `rps` (ranked probability score
of lap-1 positions, mean per race), `mae` (median position), `mae_top10_grid` and
`mae_rest` (by grid slot), `coverage_0.8` (inclusive 80 % interval). From v2,
`headline` (`lap-1 RPS`, CV and test). `evaluation.json` has every kind.

## Stop-policy metrics

`cv` (race-grouped CV on the selection seasons) and `forward` (test seasons) of the
chosen kind, with `rate_cv` and `rate_forward` (the stop rate per track status):
`log_loss`, `brier`, `ece`, `event_rate`, `mean_prediction` over car-laps.
`evaluation.json` adds the reliability bins and the observed and predicted stop rates
per track status.
