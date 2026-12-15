# Data dictionary: models

Registered model versions and their artefacts (Milestone 8). Model cards with
results and limitations are in [`docs/models/`](../models/).

## `ml.model_version`

One row per registered version of a model. The same configuration, feature files and
code version are registered once (unique on `model_name`, `config_sha256`,
`training_data_sha256`, `code_version`); a rerun with nothing changed reports the
existing version.

| Column | Type | Meaning |
|---|---|---|
| `model_name` | text | Model, e.g. `tyre` (PK) |
| `version` | smallint | 1, 2, … per model (PK) |
| `description` | text | What the model predicts and the chosen specification |
| `spec` | jsonb | Chosen model specification (e.g. `{"model": "circuit_linear", "ridge": 100000.0, "curvature": true}`) |
| `config` | jsonb | Evaluation and training settings (seasons, folds, candidates, seed) |
| `config_sha256` | text | Hash of `config` |
| `feature_set`, `feature_set_version` | text, smallint | Feature set used (FK to `ml.feature_set`) |
| `training_data_sha256` | text | Hash of the feature files used: their paths and SHA-256 hashes |
| `training_files` | integer | Number of feature files (sessions) read |
| `training_rows` | integer | Laps the final model was fitted on (after filtering) |
| `metrics` | jsonb | `selection` (cross-validation of the chosen candidate), `forward` and `unseen_circuits` (chosen candidate and baselines), per horizon bucket |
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
  table, the forward test, the unseen-circuit test, data counts and exclusions).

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
