# Event log and replay (`live` schema)

Milestone 6. Stored OpenF1 timing is turned into canonical events (the common event
schema of ARCHITECTURE §6), stored in `live.event_log`, and replayed through the
race-state engine (`apex.racestate`, ARCHITECTURE §7). The same engine will take
live events in Milestone 18; nothing in it knows whether an event is live or replayed.

```
apex events build --seasons 2024                 # every 2024 session with OpenF1 timing
apex events build --seasons 2024 --events 2024-01 --sessions R
apex events build --seasons 2024 --refresh       # replace sessions whose events would change
apex replay --session 2024-01-R                  # replay once, record it
apex replay --session 2024-01-R --delay-seed 7   # also replay with random delivery delays and compare
apex report events --season 2024
```

Load the session's OpenF1 timing first (`apex ingest openf1`). Jolpica timing
(2018–2022) cannot be turned into events: its laps have no start times, so nothing
can be placed in time (decision H1). Those sessions are reported as
`no_openf1_timing`.

## `live.event_log`

One row per canonical event; list-partitioned by `season` (`event_log_y2018` …
`event_log_y2026`, `event_log_default`). Primary key `(season, event_id)`.

| Column | Meaning |
|---|---|
| `season` | Partition key; checked equal to the session's year |
| `event_id` | Deterministic UUIDv5 of provider, endpoint and the event's natural key. Re-validated on read |
| `session_id`, `driver_id`, `lap` | APEX identifiers |
| `event_type`, `schema_version` | Event type (closed enum) and envelope version |
| `event_time_utc` | When it happened on track |
| `available_at_utc` | When it was first knowable; never before `event_time_utc` (check constraint) |
| `ingest_time_utc` | When this row was generated. Not part of any hash |
| `source_time` | The provider's own timestamp, as given |
| `source_provider`, `source_endpoint`, `source_record_ref`, `source_sequence` | Provenance |
| `mode` | `replay` for every generated event. Historical data is never `live` |
| `quality` | Flags, e.g. `estimated` |
| `payload` | Typed payload as JSON; unknown values are null with a reason in `unknown_reasons` |
| `payload_sha256` | Hash of the canonical payload. Reading an event re-hashes it; a mismatch is an error, so a modified row cannot pass as the original |
| `generator`, `generator_version`, `ingestion_run_id` | What produced the row |

## `live.event_log_session`

One row per generated session: `event_count`, `events_sha256`, first and last
event time, `counts` per event type, `findings` (rows not turned into events or
turned into estimated ones, by reason), generator version, run and time.

`events_sha256` is computed over every event's ID, payload hash, times, lap,
driver, source, quality and mode, sorted. It ignores generation time and order, so
an unchanged session hashes the same on every run. A rerun with the same hash
writes nothing. A different hash raises `event_log_outdated` (warning) and keeps
the stored events until `--refresh` is given, which replaces that session's rows.

## `live.replay_run`

One row per recorded replay: session, engine and generator versions,
`events_sha256` of the events replayed, `arrival_order` (`available` or
`delayed:<seed>:<max delay s>`), engine `config` (lateness, idle-source timeout,
snapshot interval, whether the gap monitor ran), `events_received`, engine
`stats`, `final_seq`, `final_state_hash`, `checkpoints` (seq, leader laps, time
and state hash of every snapshot), code version, start and finish times.

## `live.live_run` (migration 0016)

One row per run: every live, simulated or recorded session and, since Milestone 20, every
replay. `mode` (`live`, `replay`, `simulated`), OpenF1's session key (null only for a `replay`),
`faults` (what was simulated to go wrong; the database refuses them for `live`), `recording`
(file below the data directory), `stats` (messages, requests, records used and ignored),
`problems` (every feed problem with start and end), start and finish times, hashes of the final
race state and events, code version. It is updated every ten seconds while running. A run
without `finished_at` was interrupted.

`stats.ended` says how a run ended: `completed`, `stopped`, `interrupted` or `failed`.

## `live.run_board` (migration 0018)

How a run was started and what it looks like, one row per run, overwritten while it goes on.
The dashboard shows this. Nothing is calculated from it.

| Column | Meaning |
|---|---|
| `run_id` | Run (`live.live_run`) |
| `request` | How it was started: race, car or team, laps, speed, fault |
| `alive_at` | Last sign of life, every two seconds. A run without `finished_at` that has been silent for ten seconds has died and is shown as interrupted |
| `built_at`, `board` | When the picture was made, and the picture: running order, gaps, tyres, track, weather, race control, advice in force, open alerts, data problems. Unknown values are null, with the reason under `unknown` |

## `live.live_event` (migration 0016)

Every change to the events of a run in the order received. `seq` counts them, `received_at` is
the time of receipt. `change` is `received` (a new event or a new version of one, with its full
content) or `withdrawn` (the provider corrected it away; only `event_id`). Rows are never
updated: a trigger refuses it. Live events stay here and are not mixed with the generated
history in `live.event_log`. See `docs/architecture/live_mode.md`.

## `live.alert` (migration 0017)

Alerts of a run, in order. `seq` counts the rows. Rows are never updated: a trigger refuses it.

| Column | Meaning |
|---|---|
| `run_id`, `seq` | Run (`live.live_run`) and number of the row |
| `change` | `raised` or `ended` |
| `at` | When, in race time |
| `alert_seq` | The `seq` with which the alert was raised; the same number for `raised` |
| `kind` | `pit_now`, `track_status`, `undercut_threat` (off by default), `undercut_chance`, `rival_stop`, `penalty`, `rain`, `pace_loss`, `data_problem` |
| `about` | What it is about, e.g. the rival |
| `driver_id` | Our car concerned; null when it concerns the whole race |
| `urgency` | `act`, `watch` or `info` |
| `basis` | `fact` (observed), `prediction` (a model says so) or `data` (about the feed) |
| `lap` | Last lap our car had completed |
| `valid_until` | When it ends by itself; null when it ends with its reason |
| `text`, `reason`, `detail` | The message, the facts or numbers behind it, and those numbers as JSON |
| `recommendation_id` | The recommendation behind it, if any |

## `live.advice_status` (migration 0017)

What became of each recommendation of a run. The recommendation itself stays as issued in
`strategy.recommendation`. Rows are never updated.

| Column | Meaning |
|---|---|
| `run_id`, `seq`, `recommendation_id` | Run, number of the row, recommendation |
| `status` | `in_force`, `replaced`, `followed`, `expired` or `withdrawn` |
| `at`, `reason` | When and why |
| `asked_at` | Only with `in_force`: the moment that called for it, so `at` − `asked_at` is the wait |
| `valid_until` | Only with `in_force`: when it expires without newer advice |
| `act_by` | Only with `in_force`: when our car must be called in at the latest to follow it |

See `docs/architecture/live_strategy.md` for the rules.

## How events are placed in time (decision H2)

`available_at_utc = event_time_utc` unless stated. Live publication latency (a few
seconds) is not modelled.

| Event | From | `event_time_utc` | Unknown / flagged |
|---|---|---|---|
| `LapCompleted` | `timing.lap` | lap start + lap time. Without a lap time: the driver's next lap start, if that lap is not an out-lap. Otherwise not generated (`lap_not_placed_in_time`) | `is_pit_in_lap`, `deleted`: not provided by OpenF1. `position`: not provided (OpenF1 laps carry none) |
| `PitExit` | `timing.pit_stop` | the stored pit time | Stationary time: not provided |
| `PitEntry` | `timing.pit_stop` | pit time − pit-lane time; `estimated` | Not generated without a pit-lane time (`pit_entry_unknown`, mostly practice garage runs) |
| `StintStarted` | `timing.stint` | stint from lap 1: the driver's first lap start. Later stint: exit of the pit stop on the lap before. Else the start of the stint's first lap or, for lap 1, the session start: `estimated` (`stint_start_estimated`). Else not generated (`stint_not_placed_in_time`). In races and sprints a stint dated one lap early starts on its out-lap: `stint_lap_corrected` | `is_new_set`: not provided. Unmapped compound: invalid source value |
| `RaceControlMessage` | `timing.race_control_message` | published time | Sector below 1 → null. No category → not generated |
| `WeatherObserved` | `timing.weather_sample` | sample time | `pressure_mbar` is stored as hPa (equal units). Rainfall other than 0/1, humidity outside 0–100, wind direction outside 0–360, negative wind speed: invalid source value |
| `PenaltyIssued`, `PenaltyServed` | Stewards' decisions in `timing.race_control_message` (generator version 2, decision C1) | published time | Type (time, drive-through, stop/go), seconds and reason are read from the message, which is kept in `source_message`. Wording that names a penalty but cannot be read: not generated (`penalty_not_read`). Unknown car number: not generated (`penalty_unknown_car`) |
| `CarRetired` | `timing.session_result` (race and sprint, `dnf` or `dns`) | the driver's last completed lap; available one lap time later (the car failed to complete another lap); both `estimated`. With no completed lap: the session start | Reason: not provided |

Why the pit time is the exit: in every 2024 race, pit time − pit-lane time falls a
fixed, circuit-specific 1–24 s before the in-lap's line crossing. That only fits
an exit time; an entry time would put the car in the lane before it reached the
pit entry.

Session status and track status are not generated: the race-state reducer derives
them from race-control messages, the same way for live and replayed events
(decision H3).

## How a replay runs

Events are delivered in `available_at_utc` order, with the replay clock at each
event's availability. The engine buffers events until every active source has
passed them by its lateness (10 s), or the clock has; applies them in canonical
order; rebuilds from the nearest snapshot when an event arrives late; drops exact
duplicates and resolves conflicting versions of an event (the later version
wins). In races and sprints a cadence monitor reports streams that fall silent
(laps per driver after 4 min, weather after 3 min) while the session runs and the
track is not red-flagged.

`--delay-seed` replays the same events again with seeded random delivery delays
of up to 2 minutes (without the monitor, whose reports depend on timing) and
checks the final state is identical.

## Findings from the first 2024 run (2026-12-14)

* 120 sessions, 103,155 events in 16 s (68 MB): 62,874 laps, 11,456 weather
  samples, 8,917 stints, 8,309 pit exits, 6,301 pit entries, 5,242 race-control
  messages, 56 retirements. A rebuild found all 120 sessions unchanged.
* Every session was replayed in availability order and with random delays: all
  120 final states are identical. 73,713 of the delayed events arrived late and
  were revised in. About 1 s per race for a delayed replay.
* Not placed or estimated: 1,227 laps without a lap time before an out-lap
  (practice and qualifying, 71 in races); 2,007 pit stops without a lane time
  (practice garage runs; none in races); 5,330 stint starts estimated (practice
  and qualifying runs from the garage; 98 in races); 6 stints not placed (Monza: 4
  stints starting on lap 45 after the finish, Qatar: 2 lap-1 retirements with a
  second stint and no pit stop). 1 duplicate stint row merged (2024-08-FP1).
* Cadence gaps in races: 2. Norris, Austria, lap 64 (retired, but classified, so
  OpenF1 sets no `dnf` flag) and Hülkenberg, Brazil (disqualified). Both are real
  silences, reported as gaps rather than invented retirements.
* After the Japanese GP red flag OpenF1 dates some drivers' lap 2 before their lap
  1; the monitor uses each car's latest line crossing, not its highest lap.

## Penalties added (generator version 2, 2026-12-15)

* All 16,850 stored race-control messages of 2023–2025 were read: 169 penalties issued and
  23 served, none unread, no unknown car numbers.
* **"Served" messages exist only in 2025.** For 2023 and 2024 nothing says whether a penalty
  was served, so it must be reported as unknown, not as "not served".
* All 350 sessions were rebuilt. Apart from the penalty events each session is identical to
  version 1, and the lap features built from the race states did not change (82,142 rows).
* A rebuild replaces the stored history. Version 1 was backed up first, and the backup was
  restored and compared: `data/backups/live_events_generator_v1_2026-12-15.dump` (not in Git).

## Early stints corrected (generator version 3, 2026-12-17, decision X9)

* OpenF1 dates 426 stints one lap early, on the in-lap: 57 in 2023-03, 37 in 2023-06, 32 in
  2023-08, 36 in 2024-03, 23 in 2024-08, 41 in 2024-09, 79 in 2025-01, 39 in 2025-08 and 82 in
  2025-10. No other race or sprint has any.
* **Rule** (`apex.domain.stints`): a car's later stints are matched in order to its out-laps,
  which OpenF1 flags separately or a recorded stop proves. Each stint keeps its lap or moves
  one lap later, whichever leaves the fewest unmatched. It moves only onto a proven out-lap.
* The event carries the corrected `lap` and tyre laps and the quality flag
  `stint_lap_corrected`. `timing.stint` keeps OpenF1's values.
* **86 stints fit no out-lap and were left as they are** (`stint_lap_doubtful`): 19 in
  2025-06-S, 15 in 2025-06-R, 20 in 2025-13-R, 12 in 2023-12-S, 10 in 2025-23-S, 4 in 2024-14-R,
  2 in 2024-23-R, and 1 each in 2023-08-R, 2025-13-S, 2025-19-S and 2025-22-R.
* If two stints of a car start at the same moment, only the later one becomes an event
  (`stint_superseded`): 5 in 2025-01-R, between stops on consecutive laps.
* Practice and qualifying are not corrected: cars go out and in all the time there, and
  nothing proves which lap is right.
* All 350 sessions were rebuilt: 302,286 events. Only the nine races changed. Version 2 is
  backed up in `data/backups/live_events_generator_v2_2026-12-17.dump` (not in Git).

## Not generated yet

* OpenF1 `position` and `intervals` (decision E4): positions and gaps in the race
  state are derived from line crossings only (`order_at_line`, gaps at the line).
* Sector events, overtakes (no structured source yet), telemetry batches.
* Persisted state snapshots (`race_state_snapshot`): snapshots are in memory, and
  their hashes are recorded per replay (decision H5).

## `live.ghost_follow` (migration 0022)

Milestone 34. A ghost asked for in a run going on, whoever started the run. The run looks for new
rows about once a second and writes down what became of them, so rows change (unlike the ghosts
themselves). Nothing but starting and ending a ghost can be asked this way.

| Column | Meaning |
|---|---|
| `ghost_follow_id` | PK (uuid) |
| `run_id`, `driver_id` | Run (`live.live_run`) and car (`driver`) |
| `plan` | Stops as typed: `now:hard`, `25:hard,41:soft` or `none` |
| `name` | Name given to the ghost; empty for one made from the plan |
| `asked_at`, `changed_at` | When it was asked for and when the run last changed the row (UTC) |
| `stop_asked` | Whether the run was asked to end it |
| `status` | `asked`, `following`, `refused` or `ended` |
| `reason` | Why it was refused or has ended (then never null), or what it is waiting for |
| `ghost_scenario_id` | The stored ghost (`strategy.ghost_scenario`), once it has begun |
