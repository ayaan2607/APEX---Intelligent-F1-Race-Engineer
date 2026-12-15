# Data dictionary: models

Registered model versions and their artefacts (Milestones 8 and 9). Model cards with
results and limitations are in [`docs/models/`](../models/).

## `ml.model_version`

One row per registered version of a model. The same configuration, feature files and
code version are registered once (unique on `model_name`, `config_sha256`,
`training_data_sha256`, `code_version`); a rerun with nothing changed reports the
existing version.

| Column | Type | Meaning |
|---|---|---|
| `model_name` | text | Model: `tyre`, `pace` or `anomaly` (PK) |
| `version` | smallint | 1, 2, … per model (PK) |
| `description` | text | What the model predicts and the chosen specification |
| `spec` | jsonb | Chosen model specification (e.g. `{"model": "circuit_linear", "ridge": 100000.0, "curvature": true}`) |
| `config` | jsonb | Evaluation and training settings (seasons, folds, candidates, seed). `pace`: `{"pace": …, "anomaly": …}` (both are built by one run); `anomaly`: its settings plus `pace_version` |
| `config_sha256` | text | Hash of `config` |
| `feature_set`, `feature_set_version` | text, smallint | Feature set used (FK to `ml.feature_set`) |
| `training_data_sha256` | text | Hash of the feature files used: their paths and SHA-256 hashes |
| `training_files` | integer | Number of feature files (sessions) read |
| `training_rows` | integer | Laps the final model was fitted on (after filtering) |
| `metrics` | jsonb | `selection` (cross-validation of the chosen candidate), `forward` and `unseen_circuits` (chosen candidate and baselines): per horizon bucket for `tyre`, per subgroup for `pace` (which adds `advantage`); `anomaly`: `operating_points` |
| `artefact_path` | text | Saved model, relative to `<data_dir>/models/` |
| `artefact_sha256` | text | Hash of the saved model; loading refuses a file that no longer matches |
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
