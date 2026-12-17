# Canonical event schema (schema version 1)

Code: `src/apex/domain/events/`. Historical replay and live ingestion produce the same
`EventEnvelope`, and the race-state engine accepts nothing else.

## Envelope

| Field | Type | Meaning |
|---|---|---|
| `event_id` | UUID | UUIDv5 of (provider, endpoint, event type, natural key). Computed by `make_event`, verified on construction |
| `schema_version` | int | Must equal `EVENT_SCHEMA_VERSION` (1). Older versions are rejected until an upcaster exists |
| `event_type` | `EventType` | Must match the payload class |
| `session_id` | `YYYY-RR-<type>` | e.g. `2024-16-R` |
| `driver_id` | slug or null | Required for driver-scoped types, forbidden otherwise |
| `lap` | int ≥ 0 or null | Required for `lap_completed` and `sector_completed` |
| `event_time_utc` | aware UTC | When it happened on track |
| `available_at_utc` | aware UTC | When it became knowable; ≥ `event_time_utc`. Replay releases events by this field |
| `ingest_time_utc` | aware UTC | When APEX received it |
| `source_time` | text or null | Provider's original timestamp text, unchanged |
| `source` | `SourceRef` | provider, endpoint, optional record ref and sequence |
| `mode` | live / replay / simulated | Delayed historical data is never `live` |
| `quality` | set of `QualityFlag` | estimated, interpolated, conflicting_sources, late, partial, source_marked_inaccurate, stint_lap_corrected |
| `payload` | typed payload | Selected by its `kind` field |

## Unknown values

A payload field may be `null` only if `unknown_reasons` names it with an
`UnknownReason`, unless the field is "not applicable when null" (listed below). A
field cannot have both a value and a reason.

## Event types

| Type | Driver | Natural key (after provider, endpoint, type) | Fields (N/A-when-null in *italics*) |
|---|---|---|---|
| `session_status_changed` | – | session, event time, raw_status | status, raw_status |
| `track_status_changed` | – | session, event time, raw_code | status, raw_code, *raw_message* |
| `race_control_message` | – | session, event time, category, message | category, message, *flag*, *scope*, *sector*, driver_ids |
| `lap_completed` | ✓ | session, driver, lap | lap_time_ms, sector_1..3_ms, is_pit_in_lap, is_pit_out_lap, deleted, *deletion_reason*, position |
| `sector_completed` | ✓ | session, driver, lap, sector | sector, sector_time_ms |
| `position_changed` | ✓ | session, driver, event time, position | position |
| `interval_update` | ✓ | session, driver, event time | gap_to_leader_ms, interval_to_ahead_ms, laps_down |
| `pit_entry` | ✓ | session, driver, event time | – |
| `pit_exit` | ✓ | session, driver, event time | pit_lane_duration_ms, stationary_duration_ms |
| `stint_started` | ✓ | session, driver, stint_number | stint_number, compound, raw_compound, tyre_age_laps_at_start, is_new_set |
| `penalty_issued` | ✓ | session, driver, event time, penalty_type | penalty_type, *seconds* (required for time penalties), reason, source_message |
| `penalty_served` | ✓ | session, driver, event time | penalty_type |
| `car_retired` | ✓ | session, driver | reason |
| `weather_observed` | – | session, event time | air/track temp °C, humidity %, pressure hPa, rainfall, wind m/s and degrees |
| `overtake` | ✓ (overtaking car) | session, driver, event time, overtaken driver | overtaken_driver_id, position |
| `telemetry_batch` *(provisional)* | ✓ | session, driver, window start, window end | window, sample_count, speed and pedal/DRS fractions |
| `data_gap_detected` | – | session, event time, stream, affected driver | stream, detector, *affected_driver_id*, last_seen_utc |
| `heartbeat` | – | session, event time | – |

Durations are integer milliseconds.

## Deduplication and corrections

The same source record always yields the same `event_id`. If two events share an
`event_id` but differ in `payload_fingerprint()`, the source has corrected or
contradicted itself: this is a conflicting duplicate and must be recorded, not
silently dropped (handled in Milestone 6).

Events about the same fact from different providers have different IDs by design;
cross-source reconciliation is Milestone 4.

## Changing the schema

Any change to a payload's fields, the envelope, or a natural key bumps
`EVENT_SCHEMA_VERSION` and needs an upcaster for stored events. Adding an
`EventType` also bumps it. Tests fail if an event type lacks a registry entry or a
sample.
