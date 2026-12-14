# Data dictionary: `ref` schema (migrations 0001–0002)

OpenF1 timing ingestion (Milestone 3) also writes here: it sets `session.lifecycle`
to `completed` or `cancelled` from timing evidence, fills a missing `start_utc`, adds
practice `session_entry` rows and creates drivers missing from the reference data.
Those rows carry `source_provider = openf1`.

Reference data. Every table except `source_id_map` also has the **provenance
columns**:

| Column | Meaning |
|---|---|
| `source_provider` | Provider the row came from (`fastf1`, `openf1`, `jolpica`, `open_meteo`, `manual`, `apex_derived`) |
| `ingestion_run_id` | `meta.ingestion_run` that wrote the row (required) |
| `created_at`, `updated_at` | Row timestamps (UTC) |

**Null means "not provided by the source"** for reference data. Times are
`timestamptz` in UTC. IDs follow `docs/architecture/ARCHITECTURE.md` §13 (B1, B2).

## season
| Column | Type | Meaning |
|---|---|---|
| `year` | smallint PK | 1950–2100 |
| `regulation_era` | text | `2017-2021`, `2022-2025`, `2026-`; null before 2017 |

## circuit
| Column | Type | Meaning |
|---|---|---|
| `circuit_id` | text PK | APEX slug, e.g. `monza` |
| `name` | text | Circuit name |
| `locality`, `country` | text | Location |
| `latitude`, `longitude` | double | Degrees (WGS84) |
| `timezone` | text | IANA timezone |

## circuit_layout
| Column | Type | Meaning |
|---|---|---|
| `layout_id` | text PK | Slug |
| `circuit_id` | text FK | Circuit |
| `name` | text | Layout name |
| `valid_from_year`, `valid_to_year` | smallint | Seasons the layout applies to; `valid_to_year` null = still current |
| `length_m` | int | Lap length, metres |
| `corners` | smallint | Number of corners |
| `pit_lane_length_m` | int | Pit-lane length, metres |
| `pit_speed_limit_kph` | smallint | Pit-lane speed limit, km/h |

## team / team_season
| Column | Type | Meaning |
|---|---|---|
| `team.team_id` | text PK | Constructor entity slug; each rebrand is its own team |
| `team.name` | text | Constructor name |
| `team.lineage_id` | text | Slug shared by a continuous entry across rebrands |
| `team_season.(team_id, year)` | PK | Participation in a season |
| `team_season.display_name` | text | Name used that season |
| `team_season.power_unit` | text | Power-unit supplier |

## driver
| Column | Type | Meaning |
|---|---|---|
| `driver_id` | text PK | Slug, e.g. `max_verstappen` |
| `given_name`, `family_name` | text | Names |
| `code` | text | Three-letter code, e.g. `VER` |
| `nationality` | text | Nationality |
| `date_of_birth` | date | Date of birth |
| `permanent_number` | smallint | Career number 1–99 (not an identity) |

## event
| Column | Type | Meaning |
|---|---|---|
| `event_id` | text PK | `<year>-<round two digits>`; CHECK enforces it matches year and round |
| `year` | smallint FK | Season |
| `round` | smallint | Round 1–99; unique with year |
| `name` | text | Event name |
| `circuit_id` | text FK | Circuit |
| `layout_id` | text FK | Layout used, if known |
| `format` | text | `conventional`, `sprint_2021`, `sprint_shootout`, `sprint_qualifying` |
| `race_start_utc` | timestamptz | Scheduled race start |

## session
| Column | Type | Meaning |
|---|---|---|
| `session_id` | text PK | `<event_id>-<session_type>`; CHECK enforces it |
| `event_id` | text FK | Event |
| `session_type` | text | `FP1 FP2 FP3 SQ S Q R` (`SQ` sets the sprint grid, `S` is the sprint race) |
| `lifecycle` | text | Set from evidence only: `completed` (results or timing data exist), `scheduled` (in the future), `unconfirmed` (in the past, not yet confirmed by any source), `cancelled`. Ingestion never downgrades `completed` or `cancelled` |
| `scheduled_date` | date | Scheduled date. Some sources (Jolpica before 2022) give a date but no time; then `start_utc` is null |
| `start_utc`, `end_utc` | timestamptz | Session times; end ≥ start; `scheduled_date` must equal the UTC date of `start_utc` |
| `start_utc_source` | text | Provider that set `start_utc` (migration 0004); null for rows dated before it existed. Precedence (decision F5): OpenF1 replaces a different start only when its own first lap began within 10 min before to 2 h after OpenF1's start; the Jolpica reference pipeline then keeps that start (and the event's `race_start_utc`) and reports its own value as `superseded_value` |

## session_entry
| Column | Type | Meaning |
|---|---|---|
| `(session_id, driver_id)` | PK | A driver's entry |
| `team_id` | text FK | Team entered for |
| `car_number` | smallint | 1–99, unique within the session |

## compound_allocation
| Column | Type | Meaning |
|---|---|---|
| `(event_id, role)` | PK | Role: `soft`, `medium`, `hard`, `intermediate`, `wet` |
| `pirelli_compound` | text | `C0`–`C6`, or 2018 names (`HYPERSOFT` … `SUPERHARD`) |
| `citation` | text | Must contain a source URL |

## source_id_map
| Column | Type | Meaning |
|---|---|---|
| `(provider, entity_type, external_id)` | PK | A provider's identifier |
| `apex_id` | text | The APEX identifier it maps to (several external IDs may map to one APEX ID) |
| `ingestion_run_id` | uuid FK | Run that created the mapping |
| `created_at` | timestamptz | When created |

## Jolpica mapping (Milestone 2)

| APEX | Jolpica |
|---|---|
| `circuit.circuit_id` | `circuitId` (Jolpica gives no timezone; `timezone` stays null) |
| `driver.driver_id` | `driverId` |
| `team.team_id` | `constructorId`; `team_season.display_name` is that season's `name` |
| `team.lineage_id` | `config/reference/team_lineage.toml` (cited); uncurated teams are their own lineage |
| `event.event_id` | `season` + `round` |
| `event.format` | Inferred from the session keys listed: `SprintQualifying` → `sprint_qualifying`, `SprintShootout` → `sprint_shootout`, `Sprint` only → `sprint_2021`, otherwise `conventional`; checked against `config/regulations` |
| `session` | One row per key listed (`FirstPractice`… `SprintQualifying`, plus the race); `SprintShootout` and `SprintQualifying` both map to `SQ`. Missing expected sessions are reported, never created |
| `session_entry` | Race, qualifying and sprint result rows (`number`, `Driver`, `Constructor`) |

IDs that are not valid slugs are slugified and reported; each mapping is in
`source_id_map`.
