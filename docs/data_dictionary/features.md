# Feature sets (`ml` schema + Parquet)

Milestone 7. Features are computed from the race state as it was known at a
moment, never from anything later (ARCHITECTURE §2, "no leakage by construction").
The race state is the Milestone 6 engine fed with the stored events, so research
features and live features come from the same code.

```
apex features build --seasons 2023-2025              # races and sprints
apex features build --seasons 2024 --events 2024-01
apex features build --seasons 2024 --refresh         # rebuild unchanged sessions too
apex report features --season 2024
```

Build the session's events first (`apex events build`). Practice and qualifying are
not built by default (decision I3); `--sessions` selects other types.

## Feature set `lap`, version 7

Version 7 (2026-12-22) adds `compounds_used` (compounds on which the car completed a lap, lap 1 included)
and `tyre_history_doubtful` (a stint on another compound began without a pit stop; unknown in sessions
without pit records), from race state version 2. Every other column equals version 5. Version 6 was a
first build of the same idea that also counted sets replaced before the start; it is kept on disk and not
used. See [`../models/close-racing.md`](../models/close-racing.md).

## Feature set `lap`, version 5

Version 5 (2026-12-17) follows the 2026 race-control messages (decision N3): virtual safety
cars announced as `VSC DEPLOYED`, red flags given only as text, and restarts announced with
`SAFETY CAR LIGHTS ON`, `STANDING START` or `EXTRA FORMATION LAP`; after the last two the
track status stays at safety car for 3 minutes (race-state rule
`track_status_from_race_control` v3). A green lap followed by an out-lap is an in-lap even
without a pit record. Stops whose lap OpenF1 gave wrongly are moved to the lap their time
proves (see `timing.md`, `pit_lap_corrected`). The columns are the same. Rows of earlier seasons
changed only in Monaco 2024 (laps 3–6), the Miami 2025 sprint (laps 3–6) and one car in Spain
2025 (laps 8–12). Slow laps in the 2026 training laps fell from 4.0 % to 1.4 % (2025: 0.9 %).

Version 4 (2026-12-17) has corrected tyres in nine races (2023-03, 2023-06, 2023-08, 2024-03,
2024-08, 2024-09, 2025-01, 2025-08, 2025-10). OpenF1 dates 426 stints there one lap early, so
version 3 showed the new tyre one lap before the stop (decision X9, see
[`live.md`](live.md)). Of those races' 10,819 rows, 7,819 have another tyre age and 1,220 another
compound; 666 of the latter are from Monaco 2024, where 1,201 rows exist. The columns are the
same, and so is every row of the other 79 sessions.

Version 3 (2026-12-15) corrects sessions without pit records. OpenF1 has none for the
first six races of 2023 and the sprint 2023-04-S, and version 2 reported that as "no
stop": `pit_stops` 0 and `label_is_pit_in_lap` False on every lap. 69 in-laps passed the
clean-lap filter that way (44 of them reached the tyre and pace training laps). Version
3 takes stops from the source's out-lap flags there and says so in the new column
`pit_source` (see [Pit stops](#pit-stops-recorded-or-inferred)). Nothing else changed:
the other sessions' rows equal version 2's apart from the new column.

Version 2 (2026-12-15) changed values, not columns: track status (`track_status`,
`label_track_status_worst`, and so `last_lap_green` and `recent_median_lap_ms`) now
treats starts and restarts announced behind the safety car as safety-car running
until the rolling start (race-state rule `track_status_from_race_control` v2). In
version 1 those laps were labelled green: the 2025 Belgian GP's first laps behind
the safety car passed the clean-lap filter. Files of versions 1 to 6 are kept on disk;
new builds write version 7.

One row per driver and lap `n >= 2` of a race or sprint. The **cutoff** is the
moment the driver's lap `n-1` completion became available, i.e. the start of lap
`n`. Every feature comes from the race state built from exactly the events
available at the cutoff.

Columns have exactly one role:

| Role | May be used for | Columns |
|---|---|---|
| key | identity | `session_id`, `driver_id`, `lap` |
| meta | grouping, splitting, auditing | `season`, `circuit_id`, `session_type`, `team_id`, `cutoff_utc`, `features_as_of_utc`, `pit_source`, `unknown` |
| feature | model inputs | below |
| target | what to predict | `target_*` |
| label | filtering and analysis only; never inputs | `label_*` |

### Features (known at the cutoff)

| Column | Type | Meaning | Unknown when |
|---|---|---|---|
| `laps_completed` | int | Laps the car had completed (normally `n-1`) | never |
| `leader_laps` | int | Laps completed by the leader | never |
| `order_at_line` | int | Running order at the car's last crossing (laps, then crossing time) | no crossing |
| `laps_down_at_line` | int | Laps behind the leader at that crossing | no crossing |
| `gap_to_leader_at_line_ms` | int | Behind the leader's crossing of the same lap | car is a lap or more down |
| `interval_to_ahead_at_line_ms` | int | Behind the car ahead on the same lap | leader (`not_observable`) |
| `compound` | str | Compound role fitted (`soft`, `medium`, `hard`, `intermediate`, `wet`) | no stint seen yet |
| `stint_number` | int | Stint number | no stint seen yet |
| `tyre_age_laps` | int | Laps on the set at the cutoff (age at stint start + laps since) | no stint seen yet |
| `stint_laps` | int | Laps completed in the current stint | no stint seen yet |
| `pit_stops` | int | Pit-lane visits completed (pit exits seen; out-laps completed when `pit_source` is `inferred`) | `inferred` only: an earlier lap was not seen (`lap_not_seen`) or has no out-lap flag (`out_lap_flag_unknown`) |
| `last_lap_time_ms` | int | Time of lap `n-1` | missing in source |
| `last_lap_green` | bool | Lap `n-1` ran entirely under green (from race-control messages known at the cutoff) | no previous crossing |
| `recent_median_lap_ms` | float | Median of the stint's last 3 green laps (from line crossings; out-lap excluded) | no green lap in the stint yet |
| `recent_laps` | int | Laps in that median (0–3) | never |
| `track_status` | str | Track status at the cutoff (derived from race control, H3) | before the first status message |
| `air_temp_c`, `track_temp_c`, `humidity_pct`, `wind_speed_mps` | float | Latest weather sample | no sample yet |
| `rainfall` | bool | Latest rainfall flag | no sample yet |
| `weather_age_s` | float | Seconds since that sample became known | no sample yet |

Note on pit stops: the next lap starts before the car leaves the pit lane, so at
an out-lap's cutoff the old tyre set is still the known one (`compound` is the old
compound; `label_compound` the new one). This is correct as-of behaviour.

### Targets (lap `n`)

`target_lap_time_ms`, `target_sector_1_ms`, `target_sector_2_ms`,
`target_sector_3_ms`: from the lap's `LapCompleted` event; null if missing in the
source.

### Labels (known only after lap `n`)

| Column | Meaning |
|---|---|
| `label_lap_end_utc` | When lap `n` was completed |
| `label_is_pit_out_lap` | OpenF1's out-lap flag |
| `label_is_pit_in_lap` | A pit entry or exit is recorded on lap `n`; when `pit_source` is `inferred`, lap `n+1` is an out-lap (null when the car has no lap `n+1`) |
| `label_compound`, `label_stint_number`, `label_tyre_age_laps` | Tyre state at the end of lap `n` (the set the lap was run on) |
| `label_track_status_worst` | Most severe status in force during the lap's own window (end minus lap time, to end); order green < yellow < VSC ending < VSC < safety car < red |
| `label_unknown` | `column:reason` for every null target or label |

`unknown` holds `column:reason` for every null key, meta or feature value. It is
meta (known at the cutoff); reasons for missing targets and labels are kept apart
in `label_unknown`, because they are only known later.

### Pit stops: recorded or inferred

`pit_source` is the same for all rows of a session:

* `recorded`: the session has pit records; stops come from them.
* `inferred`: it has none. A lap is an in-lap when the car's next lap carries the
  source's out-lap flag, and `pit_stops` counts the out-laps completed by the cutoff.
  A flag on lap 1 is a pit-lane start, not a stop.

In sessions with pit records the rule finds 2,316 of 2,319 recorded stops and no false
ones; the three it misses are cars that never left the pits again. For the same reason a
car's last lap has no in-lap label in an `inferred` session (`no_following_lap`), and an
unknown label is not clean.

Inferred sessions (13 of 88): the seven above, and six sprints in which no car stopped
(2023-18, 2023-20, 2024-11, 2024-19, 2024-21, 2025-13). In those only the last lap of
each car changes, from False to unknown.

Whether a session has pit records is a fact about its data, read from the whole session;
the stop count itself uses only laps known at the cutoff. The race state does not infer
stops: `CarState.pit_stops` still counts pit exits seen.

The stop model and the undercut data (`stop_rows`, `undercut_attempts`) use `recorded`
races only.

### Rows not produced

* Lap 1: no completed lap before it defines a cutoff; the standing start is a
  separate model (StartModel).
* A lap the driver never completed (finished, retired, or the lap could not be
  placed in time): counted as `no_target_lap` in the file's findings.

### Clean laps

`apex.features.store.clean_lap_filter()`: a lap time exists; green at the cutoff and
throughout the lap; neither pit in- nor out-lap (if either is unknown the lap is not
clean); compound known and unchanged during the lap. Rain, traffic and outliers are
not filtered: they are effects to study.

## How leakage is prevented and tested

1. **By construction.** Rows are computed from the engine state after the events
   available at the cutoff, in one pass ordered by availability
   (`apex.features.laps.lap_rows`).
2. **Timestamp audit.** Every observed or derived value a feature uses carries the
   time it became known; a value later than the cutoff raises `LeakageError`.
   `features_as_of_utc` records the latest one.
3. **Definition check.** `features_as_of` rebuilds a row from a fresh replay of only
   the events available at its cutoff. Tests compare every row with it on synthetic
   races, including property tests with random publication delays; every real build
   re-derives 3 rows per session the same way and fails the session on a difference.
4. **Column roles.** Targets are `target_*`, labels `label_*`, and neither can be a
   feature; a test enforces it.
5. **Mutation check (2026-12-15).** Ordering events by event time instead of
   availability was caught by both the delay property test and the
   delayed-weather test.

## `ml.feature_set`

One row per (feature set, version): description, column definitions (name, role,
type, meaning) and their SHA-256. Building with a changed definition under an
already registered version is refused: bump `apex.features.laps.VERSION`.

## `ml.feature_file`

One row per (feature set, version, session): `events_sha256` of the events used,
`relative_path` under `data/processed`, file `sha256`, `size_bytes`, `row_count`,
`findings`, `leakage_checks` (rows re-derived from truncated replays), code version,
run and build time. A session is rebuilt when its events, the version or the file
changed; a rebuild from the same events is byte-identical.

Files: `data/processed/features/lap/v4/season=<YYYY>/session_id=<id>/data.parquet`,
zstd, one file per session, rows sorted by driver and lap.
