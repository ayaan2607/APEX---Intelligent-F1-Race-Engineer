# Data dictionary: `meta` schema (migration 0001)

Provenance and data quality.

## ingestion_run
One execution of an ingestion pipeline.

| Column | Type | Meaning |
|---|---|---|
| `run_id` | uuid PK | Run identifier |
| `pipeline` | text | Pipeline name |
| `code_version` | text | Git commit (or version) of the code that ran |
| `params` | jsonb | Parameters (seasons, sessions, options) |
| `started_at` | timestamptz | Start (UTC) |
| `finished_at` | timestamptz | End; null while running; ≥ `started_at` |
| `status` | text | `running`, `succeeded`, `partial`, `failed` |
| `error` | text | Failure detail |
| `stats` | jsonb | Counts (fetched, inserted, rejected, …) |

## raw_artifact
A raw response or file saved unchanged under `data/raw/`, at
`<provider>/<endpoint>/<request hash>-<content hash>.json`. A changed response is a
new file, so earlier versions are kept. The newest artifact for a request serves
as the cache; its SHA-256 is verified before use.

| Column | Type | Meaning |
|---|---|---|
| `artifact_id` | uuid PK | Identifier |
| `run_id` | uuid FK | Run that fetched it |
| `provider` | text | Provider |
| `endpoint` | text | Endpoint or dataset |
| `request_params` | jsonb | Request parameters (never credentials) |
| `storage_path` | text | Path relative to the data root |
| `sha256` | text | Lower-case hex SHA-256 of the content; indexed for cache lookups |
| `size_bytes` | bigint | Size, ≥ 0 |
| `fetched_at` | timestamptz | Fetch time (UTC) |
| `http_status` | smallint | HTTP status, if applicable |
| `licence_note` | text | Terms the data was obtained under |

## data_quality_issue
A problem detected in source data. Issues are recorded, never silently fixed.

| Column | Type | Meaning |
|---|---|---|
| `issue_id` | uuid PK | Identifier |
| `run_id` | uuid FK | Run that detected it |
| `entity_type` | text | Kind of record affected |
| `entity_key` | jsonb | Key of the affected record |
| `rule` | text | Validation rule that fired |
| `severity` | text | `info`, `warning`, `error` |
| `detail` | text | Explanation, including original source values |
| `detected_at` | timestamptz | When detected |
| `resolved_at` | timestamptz | When resolved; null if open |
