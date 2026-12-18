# Data dictionary: `timing` schema (migrations 0003–0004)

Session timing observations. **One source per session** (decision F1): seasons
from 2023 come from the OpenF1 historical API; 2018–2022 come from Jolpica, which
provides race laps (time and position only), race pit stops and race, sprint and
qualifying results. `source_provider` on every row says which. Jolpica has no
sectors, speeds, tyres, weather, race control, practice data or sprint laps, so
those stay absent before 2023.
Every table has the provenance columns described in `ref.md` (`source_provider`,
`ingestion_run_id`, `created_at`, `updated_at`).

**Null means the provider did not report the value.** Nothing is estimated or
filled in. Durations are seconds as reported (millisecond precision), speeds km/h,
times `timestamptz` in UTC. `session_id` references `ref.session`; `driver_id`
references `ref.driver`. OpenF1 car numbers are resolved to drivers through
`ref.session_entry` and checked against the driver's three-letter code; Jolpica
driver IDs through `ref.source_id_map`.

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
| `gap_to_leader_raw` | text | The gap exactly as given (JSON), including per-phase lists; Jolpica: `"+5.123"` or `"+1 Lap"` |
| `position_text` | text | Jolpica only: classification code as given (`1`…, `R` retired, `D` disqualified, `E` excluded, `W` withdrawn, `N` not classified, `F` failed to qualify) |
| `status_raw` | text | Jolpica only: status text (`Finished`, `+1 Lap`, `Engine`, …) |
| `grid` | smallint | Jolpica only: race grid position as Jolpica gives it (after penalties); 0 = pit-lane start |

Jolpica mapping: `position` is stored only for classified rows (numeric
`position_text`). `dnf`/`dns`/`dsq` come from `position_text`: numeric → all false;
`R` → dnf; `D`/`E` → dsq; `W` → dns; anything else leaves them null (an unknown code
is reported). A numeric code with status `Disqualified` (seen in Jolpica's
2024 data) is stored as a disqualification with no position and reported as
`position_text_status_conflict`. `duration_s` is Jolpica's total time (`Time.millis`), present only for
drivers on the lead lap.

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
| `is_pit_out_lap` | boolean | Lap started in the pit lane (null from Jolpica) |
| `position` | smallint | Jolpica only: running position at the end of the lap |

Jolpica occasionally carries a stray timing with no position on a lap the driver
never reached (2018 Italian and US GPs: six such rows, e.g. a lap-46 time for a
driver who retired on lap 23). A timing numbered beyond the driver's classified lap
count contradicts Jolpica's own result: it is not stored and the session is
reported (`lap_after_retirement`, warning).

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

These are OpenF1's values, unchanged. In nine races OpenF1 dates stints one lap early, on the
in-lap. Every reader of race stints therefore goes through `apex.domain.stints` (events, live
mode) or `apex.storage.repositories.stints.load_stints` (direct reads), which count such a
stint from its out-lap (decision X9). Do not read `lap_start` of a race directly.

## pit_stop
PK (`session_id`, `driver_id`, `time_utc`).

| Column | Type | Meaning |
|---|---|---|
| `time_utc` | timestamptz | Time of the pit visit |
| `lap_number` | smallint | Lap of the visit |
| `lane_s` | double | Pit-lane time, entry to exit |
| `stationary_s` | double | Time stationary; OpenF1 reports it from the 2024 US Grand Prix |
| `stop_number` | smallint | Jolpica only: the driver's n-th stop |
| `time_local_raw` | text | Jolpica only: local time of day exactly as given (`16:15:28`) |

Jolpica gives pit times as local time of day without a date. They are converted to
UTC with the circuit's IANA time zone (`config/reference/circuit_timezones.toml`)
on the race's local date; a time more than an hour before the start is taken to be
after midnight (`pit_time_after_midnight`, info). Without a curated zone or a race
start time the stops are not stored (`pit_time_unconvertible`, error). Pit-lane
times above 120 s are kept and reported (`long_pit_stop`): they are usually a
red-flag suspension spent in the pit lane. Stops timed before the recorded race
start are kept and the session is reported (`pit_before_race_start`, warning): the
recorded start is then probably wrong. Example: Jolpica gives the 2020 Eifel GP
start as 13:10Z, but its pit times show the race began an hour earlier.

OpenF1 sometimes gives a race stop the number of another lap (10 of 26 stops of the 2026
Australian GP, one in Spain 2025). The time is right: the car leaves the pits just after
its out-lap starts. In races and sprints a stop whose number is more than one lap away from
the lap before the one under way at that time is moved to that lap, once the lap under way
is certain (an out-lap, or the next lap's start is known); see `apex.domain.pit_laps`. The
corrected stop is reported with the number given (`pit_lap_corrected`, warning).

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

OpenF1 gives lap 0 to messages before the first lap in 2026; they are stored without a lap
(`message_before_lap_one`, info). The wordings that change the track status (safety car,
virtual safety car, red flag, restarts) are kept in one place,
`apex.domain.safety_car_messages`, including the 2026 forms (`VSC DEPLOYED`, red flags as text
only, `SAFETY CAR LIGHTS ON`, `STANDING START`, `EXTRA FORMATION LAP`). A message in the
category `SafetyCar` with wording none of them knows changes nothing and is reported
(`unknown_safety_car_message`, warning).

## Jolpica vs OpenF1 (reconciliation, 2024)

`apex report reconciliation --season 2024` compared 54 sessions (26,629 laps,
825 pit stops, 1,078 results); 27 agree fully. The differences are mostly
definitional, and none changes stored data:

- **Lap 1 times** differ by 0.3–0.5 s for nearly every driver (436 findings): the
  two sources time the opening lap from different reference points. Every reported
  example is lap 1 and no race has more lap-time findings than drivers, so laps 2+
  appear to agree within 1 ms (not checked lap by lap).
- **Laps only in OpenF1** (55): the lap a driver retired on, which OpenF1 records
  and Jolpica omits. Lap 1 times missing in OpenF1 (31) include the Monaco red-flag
  lap.
- **Pit times** agree within 60 s everywhere, including Las Vegas after local
  midnight, which confirms the time-zone conversion. Exceptions: red-flag
  suspensions (Japan, Monaco, São Paulo), where Jolpica times pit entry and OpenF1
  the restart, plus 5 single stops 65–95 s apart.
- **Results:** 7 drivers retired but classified (Jolpica dnf false, OpenF1 true);
  a Zandvoort qualifying entry for a driver who did not run (Jolpica only); and
  3 São Paulo Q2 times that genuinely disagree (unresolved). Jolpica's numeric
  position for Russell's Spa disqualification led to the
  `position_text_status_conflict` rule above.
