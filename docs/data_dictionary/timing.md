# Data dictionary: `timing` schema (migration 0003)

Session timing observations, loaded from the OpenF1 historical API (2023 onwards).
Every table has the provenance columns described in `ref.md` (`source_provider`,
`ingestion_run_id`, `created_at`, `updated_at`).

**Null means the provider did not report the value.** Nothing is estimated or
filled in. Durations are seconds as reported (millisecond precision), speeds km/h,
times `timestamptz` in UTC. `session_id` references `ref.session`; `driver_id`
references `ref.driver`. OpenF1 car numbers are resolved to drivers through
`ref.session_entry` and checked against the driver's three-letter code.

## session_result
Classification of a driver in a session. PK (`session_id`, `driver_id`).

| Column | Type | Meaning |
|---|---|---|
| `car_number` | smallint | Car number in the session |
| `position` | smallint | Classified position |
| `points` | double | Points awarded (race and sprint) |
| `number_of_laps` | smallint | Laps completed |
| `dnf`, `dns`, `dsq` | boolean | Did not finish / start; disqualified |
| `duration_s` | double | Race or sprint: total time; practice: best lap. Null in qualifying |
| `q1_s`, `q2_s`, `q3_s` | double | Qualifying: best lap per phase |
| `gap_to_leader_s` | double | Gap in seconds; null when lapped or not reported |
| `laps_behind` | smallint | Laps behind the leader when lapped (`+N LAP(S)`) |
| `gap_to_leader_raw` | text | The gap exactly as given (JSON), including per-phase lists |

## starting_grid
Grid as OpenF1 lists it. OpenF1 keys it to the **qualifying** (or sprint
qualifying) session, so `session_id` is that session. Whether grid penalties are
applied is not documented. PK (`session_id`, `driver_id`).

| Column | Type | Meaning |
|---|---|---|
| `car_number` | smallint | Car number |
| `position` | smallint | Grid position |
| `qualifying_lap_s` | double | The qualifying lap listed with it |

## lap
PK (`session_id`, `driver_id`, `lap_number`).

| Column | Type | Meaning |
|---|---|---|
| `start_utc` | timestamptz | Lap start |
| `lap_time_s` | double | Lap time |
| `sector1_s`–`sector3_s` | double | Sector times |
| `speed_i1_kph`, `speed_i2_kph`, `speed_trap_kph` | double | Intermediate and speed-trap speeds |
| `is_pit_out_lap` | boolean | Lap started in the pit lane |

Tyre compound and age per lap are **not** stored here: they are derived from
`stint` by the feature layer and labelled as derived.

## stint
PK (`session_id`, `driver_id`, `stint_number`).

| Column | Type | Meaning |
|---|---|---|
| `compound_raw` | text | Compound as reported (`SOFT`, `UNKNOWN`, …) |
| `compound` | text | `soft`, `medium`, `hard`, `intermediate`, `wet`, or null if the raw value is none of these |
| `lap_start`, `lap_end` | smallint | First and last lap of the stint. `lap_end = lap_start - 1` means no lap was completed (as OpenF1 reports it) |
| `tyre_age_at_start` | smallint | Laps already on the set at the start |

## pit_stop
PK (`session_id`, `driver_id`, `time_utc`).

| Column | Type | Meaning |
|---|---|---|
| `time_utc` | timestamptz | Time of the pit visit |
| `lap_number` | smallint | Lap of the visit |
| `lane_s` | double | Pit-lane time, entry to exit |
| `stationary_s` | double | Time stationary; OpenF1 reports it from the 2024 US Grand Prix |

## weather_sample
About one reading per minute. PK (`session_id`, `time_utc`).

| Column | Type | Meaning |
|---|---|---|
| `air_temp_c`, `track_temp_c` | double | Temperatures (°C) |
| `humidity_pct` | double | Relative humidity |
| `pressure_mbar` | double | Air pressure |
| `rainfall` | smallint | Rainfall indicator as reported |
| `wind_direction_deg` | smallint | Wind direction |
| `wind_speed_ms` | double | Wind speed (m/s) |

## race_control_message
Messages as published. `message_id` is a deterministic UUID of the message's
fields, so identical messages are stored once.

| Column | Type | Meaning |
|---|---|---|
| `time_utc` | timestamptz | Publication time |
| `category`, `flag`, `scope` | text | e.g. `Flag` / `YELLOW` / `Sector` |
| `sector` | smallint | Mini-sector, for sector-scoped messages |
| `car_number`, `driver_id` | smallint, text | Car as published and its resolved driver (null if not resolved) |
| `lap_number` | smallint | Lap, in races |
| `qualifying_phase` | smallint | 1–3 in qualifying |
| `message` | text | Message text |
