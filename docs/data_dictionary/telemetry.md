# Telemetry (Parquet + `timing` index tables)

Milestone 5. Car telemetry and positions from OpenF1 (2023 onwards), stored as
Parquet with a per-session download manifest and per-lap aggregates in PostgreSQL.
There is no telemetry for 2018–2022 (FastF1 is deferred, decision E1).

Load and inspect:

```
apex ingest telemetry --seasons 2024 --events 2024-01            # whole weekend
apex ingest telemetry --seasons 2024 --sessions R                # every race
apex ingest telemetry --seasons 2024 --sessions FP1,FP2,FP3,SQ,S,Q   # later expansion
apex report telemetry --season 2024
```

Selection is by season, event id and session type only. A session can be loaded
once its OpenF1 timing is loaded (`apex ingest openf1`), because that stores its
OpenF1 key and the car numbers of its entrants.

## How a session is downloaded

| Step | Rule |
|---|---|
| Windows | All drivers, 5-minute half-open windows `[start, end)` from 90 min before OpenF1's `date_start` to 30 min after `date_end`, aligned to whole windows. A whole-session request per driver took minutes and was seen cut off with HTTP 200 (2026-12-14) |
| Request | `car_data?session_key=K&date>=…&date<…` written literally (OpenF1 answers 500 when the operators are percent-encoded parameters). Cache key: `session_key`, `date_from`, `date_to` |
| Validation before caching | Complete JSON list (or OpenF1's "no results" 404, an empty window), every row from the session, timestamp with offset inside the window, integer values. A failing response is retried (3 attempts) and never cached |
| Raw cache | `data/raw/openf1/<kind>/…json.gz`, gzip without timestamp; `meta.raw_artifact.sha256`/`size_bytes` are those of the response as received |
| Resume | Progress is written to the manifest after every window. An interrupted or failed session resumes from the cache: only missing windows are requested |
| Failure | If any window still fails, the session is `failed`, no file is written, `last_error` says why, and a `telemetry_windows_failed` error is recorded |
| Rebuild | A `complete` session whose file is missing or no longer matches its SHA-256 is reported (`parquet_integrity`) and rebuilt from the cache; the rebuilt file is byte-identical |

## Parquet files

`data/processed/telemetry/kind=<car_data|location>/season=<YYYY>/session_id=<id>/data.parquet`
(Hive partitions; one file per session and stream, all drivers; zstd level 3; written
to a temporary name and renamed). Rows are sorted by car number, then time.

| Column | Type | Meaning |
|---|---|---|
| `driver_id` | string | APEX driver id from the session's entry list; null if the car number is not entered (reported) |
| `driver_number` | int32 | Car number as given |
| `date` | timestamp (µs, UTC) | Sample time as given |
| `speed` | int32 | km/h (car_data) |
| `rpm` | int32 | Engine rpm (car_data) |
| `n_gear` | int32 | Gear, 0 = neutral (car_data) |
| `throttle` | int32 | % (car_data). 104 while the car is stationary is a sentinel (see below) |
| `brake` | int32 | 0 or 100 as given (car_data). 104 while stationary is a sentinel |
| `drs` | int32 | Raw DRS code: 0/1 off, 8 eligible, 10/12/14 open, 2/3/9 unknown (car_data) |
| `x`, `y`, `z` | int32 | Position, units undocumented by OpenF1 (location) |

Values are never altered. Exact duplicate rows are dropped and counted. Rows that
share a car and timestamp with different values keep the first and are counted
(all remain in the raw cache). Values outside plausible ranges (speed 0–400, rpm
0–20,000, gear 0–8, throttle 0–100, brake 0/100, documented DRS codes) are kept and
counted (`validation.out_of_range`).

**Stationary sentinel.** OpenF1 gives throttle and brake as **104** while a car
stands still with the engine idle or off: in 2024 Bahrain FP1 every one of 127,941
throttle=104 samples had speed 0, gear 0 and about 250 rpm, and brake=104 appeared in
the same rows. With speed 0 these are counted in `validation.stationary_sentinels`,
not as out of range; 104 with the car moving is still out of range. They are stored
as given and left out of the per-lap throttle and brake aggregates.

## timing.telemetry_manifest

PK (`session_id`, `kind`). One row per session and stream: the session-level
download manifest and file index.

| Column | Meaning |
|---|---|
| `status` | `pending` (planned), `partial` (interrupted part-way), `failed` (a window failed), `complete` (file written and verified) |
| `provider_session_key` | OpenF1 session key |
| `span_start_utc`, `span_end_utc`, `window_minutes` | Planned download span |
| `windows_planned`, `windows_cached`, `windows_empty`, `windows_failed` | Progress; `complete` requires every window cached and none failed |
| `attempts`, `last_error` | Runs that worked on this entry; last failure |
| `format_version` | Version of the Parquet layout and of the validation and aggregation rules; a new version rebuilds files, validation and lap aggregates from the cache without downloading. 2: stationary sentinel |
| `parquet_path`, `parquet_sha256`, `parquet_size_bytes` | The file (relative to `data/processed`) |
| `row_count`, `driver_count`, `drivers_expected` | Completeness: rows, drivers with samples, drivers entered |
| `first_sample_utc`, `last_sample_utc` | Time range of the samples |
| `validation` | JSON: rows received, duplicates and conflicts dropped, unmapped car numbers, drivers missing, out-of-range counts, null counts and, for car data, lap-aggregate counts |

## timing.lap_telemetry

PK (`session_id`, `driver_id`, `lap_number`), FK to `timing.lap`. Derived
(`source_provider = apex_derived`) from car data; recomputed for the whole session
when its car-data file is (re)built.

A lap is `[start_utc, start_utc + lap_time_s)`, cut at the driver's next lap start
so laps never overlap; with no lap time it ends at the
driver's next lap start; laps with neither, or with no start, get no row (counted in
the manifest's `validation.laps`). Averages are over samples (irregular ~3.7 Hz),
not weighted by time or distance.

| Column | Meaning |
|---|---|
| `samples` | Samples in the lap |
| `max_gap_s` | Longest stretch without a sample, including from lap start to first sample and last sample to lap end |
| `speed_min_kph`, `speed_mean_kph`, `speed_max_kph` | Speed |
| `throttle_mean_pct`, `full_throttle_frac` | Mean throttle; share of samples at ≥ 99 % (values outside 0–100 excluded) |
| `brake_frac` | Share of samples with brake > 0 (values outside 0–100 excluded) |
| `drs_open_frac` | Share of samples with DRS code 10, 12 or 14 |
| `rpm_mean`, `rpm_max` | Engine speed |
| `gear_changes` | Changes of gear between consecutive samples |

## Findings from the first 2024 load (2026-12-14)

Loaded: the 2024 Bahrain weekend (FP1, FP2, FP3, Q, R) and all 24 races, car data
and location; 58 streams, all complete. Values are stored as given; these findings
are what the validation reported, checked against the stored data.

* **Unmapped car numbers.** Rows whose car number is not in the session's driver list
  are kept with a null `driver_id` and reported. Almost all are a few seconds of
  stationary samples (speed 0) about 55 minutes before the start, for car numbers
  that did not take part (up to 17 at once in Abu Dhabi). Australia car 2 (no
  starter that day) has 32,266 stationary samples. Location also carries numbers
  241, 242 and 243 in nine races; they are not drivers and are not identified here.
* **Throttle/brake 104 with the car moving.** 30,265 car-data samples have 104 with
  speed above 0; 92 % of them below 20 km/h (median 2 km/h), the rest spread up to
  357 km/h; Belgium (15,406) and Austria (7,762) have the most. They count as out of
  range (only speed 0 qualifies as the stationary sentinel) and, like every pedal
  value outside 0–100, are left out of the per-lap aggregates.
* **Gear values above 8.** 553 car-data samples carry gears 9–128, mostly at low speed;
  kept and reported. `gear_changes` in `timing.lap_telemetry` counts them as changes.
* **Laps without aggregates.** Laps with no interval (no lap time and no next lap) or
  with no samples get no `timing.lap_telemetry` row; per session the report shows
  aggregated/total laps (e.g. Japan 887/908, where the race was red-flagged on lap 1).
* **DRS codes** 9 and 11 appear in practice; 11 is undocumented and reported.
