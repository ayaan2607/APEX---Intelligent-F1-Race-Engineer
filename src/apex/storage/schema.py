"""PostgreSQL table definitions (SQLAlchemy Core).

These definitions are the reference the migrations must match; an integration test
fails if they drift apart. Value sets are ``text`` columns with ``CHECK``
constraints generated from the domain enums, so the database and the code share one
vocabulary. Column meanings are documented in ``docs/data_dictionary/``.

Schemas created so far: ``ref`` (reference data), ``meta`` (provenance and data
quality), ``timing`` (session timing observations), ``live`` (canonical event log
and race-state replays) and ``ml`` (feature sets and model versions). Others are
added by the milestones that need them.
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID

from apex.core.ids import SLUG_PATTERN
from apex.domain.enums import (
    EntityType,
    EventFormat,
    EventMode,
    NominalCompound,
    Provider,
    RegulationEra,
    SessionLifecycle,
    SessionType,
    TelemetryKind,
)
from apex.domain.events import EventType
from apex.domain.identifiers import EVENT_ID_PATTERN, SESSION_ID_PATTERN
from apex.domain.quality import Severity
from apex.domain.reference import PIRELLI_COMPOUND_PATTERN

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

REF = "ref"
META = "meta"
TIMING = "timing"
LIVE = "live"
ML = "ml"
STRATEGY = "strategy"
SCHEMAS = (REF, META, TIMING, LIVE, ML, STRATEGY)

EVENT_LOG_PARTITION_PATTERN = r"^event_log_(y\d{4}|default)$"
"""Names of ``live.event_log`` partitions. They are created by migrations, not by
these table definitions, so schema comparison skips them."""

metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TelemetryStatus(StrEnum):
    """Download state of one session's telemetry stream (the manifest status)."""

    PENDING = "pending"
    """Planned; no window downloaded yet."""
    PARTIAL = "partial"
    """Some windows downloaded; the run stopped before the rest."""
    FAILED = "failed"
    """At least one window could not be downloaded or failed validation."""
    COMPLETE = "complete"
    """Every window downloaded and validated; Parquet file written and verified."""


class ScenarioKind(StrEnum):
    """What a strategy scenario describes (CLAUDE.md section 9)."""

    ACTUAL = "ACTUAL"
    """The strategies the cars really used, known only after the race."""
    PREDICTED = "PREDICTED"
    """Strategies assumed before the race from what was known then."""
    HYPOTHETICAL = "HYPOTHETICAL"
    """A what-if: strategies chosen by the user."""


class RunStatus(StrEnum):
    """Status of an ingestion run."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


class WindowKind(StrEnum):
    """Kind of pit window (M04)."""

    UNDERCUT = "undercut"
    """The focus car stops before the rival ahead."""
    OVERCUT = "overcut"
    """The rival ahead stops first; the focus car stays out."""


def _in(column: str, values: type[StrEnum], name: str) -> CheckConstraint:
    allowed = ", ".join(f"'{v.value}'" for v in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)


def sql_regex(pattern: str) -> str:
    """Adapt a Python regex for a SQL ``CHECK`` constraint.

    SQLAlchemy treats ``:name`` in constraint text as a bind parameter, so
    non-capturing groups ``(?:...)`` become plain groups, and any other colon is
    rejected rather than silently mangled.
    """
    adapted = pattern.replace("(?:", "(")
    if ":" in adapted or "'" in adapted:
        raise ValueError(f"pattern {pattern!r} cannot be embedded in a CHECK constraint")
    return adapted


def _matches(column: str, pattern: str, name: str) -> CheckConstraint:
    return CheckConstraint(f"{column} ~ '{sql_regex(pattern)}'", name=name)


def _tstz(name: str, *, nullable: bool = True) -> Column[object]:
    return Column(name, TIMESTAMP(timezone=True), nullable=nullable)


def _provenance() -> list[Column[object]]:
    """Columns every ``ref`` row carries."""
    return [
        Column("source_provider", Text, nullable=False),
        Column(
            "ingestion_run_id",
            UUID(as_uuid=True),
            ForeignKey(f"{META}.ingestion_run.run_id"),
            nullable=False,
        ),
        Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
        Column("updated_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    ]


def _provider_check() -> CheckConstraint:
    return _in("source_provider", Provider, "source_provider")


# ------------------------------------------------------------------------ meta

ingestion_run = Table(
    "ingestion_run",
    metadata,
    Column("run_id", UUID(as_uuid=True), primary_key=True),
    Column("pipeline", Text, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("params", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    _tstz("started_at", nullable=False),
    _tstz("finished_at"),
    Column("status", Text, nullable=False),
    Column("error", Text),
    Column("stats", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    _in("status", RunStatus, "status"),
    CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="finish_order"),
    schema=META,
)

raw_artifact = Table(
    "raw_artifact",
    metadata,
    Column("artifact_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "run_id", UUID(as_uuid=True), ForeignKey(f"{META}.ingestion_run.run_id"), nullable=False
    ),
    Column("provider", Text, nullable=False),
    Column("endpoint", Text, nullable=False),
    Column("request_params", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("storage_path", Text, nullable=False),
    Column("sha256", Text, nullable=False, index=True),
    Column("size_bytes", BigInteger, nullable=False),
    _tstz("fetched_at", nullable=False),
    Column("http_status", SmallInteger),
    Column("licence_note", Text),
    _in("provider", Provider, "provider"),
    _matches("sha256", "^[0-9a-f]{64}$", "sha256_hex"),
    CheckConstraint("size_bytes >= 0", name="size_non_negative"),
    schema=META,
)

data_quality_issue = Table(
    "data_quality_issue",
    metadata,
    Column("issue_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "run_id", UUID(as_uuid=True), ForeignKey(f"{META}.ingestion_run.run_id"), nullable=False
    ),
    Column("entity_type", Text, nullable=False),
    Column("entity_key", JSONB, nullable=False),
    Column("rule", Text, nullable=False),
    Column("severity", Text, nullable=False),
    Column("detail", Text, nullable=False),
    _tstz("detected_at", nullable=False),
    _tstz("resolved_at"),
    _in("severity", Severity, "severity"),
    schema=META,
)

# ------------------------------------------------------------------------- ref

season = Table(
    "season",
    metadata,
    Column("year", SmallInteger, primary_key=True, autoincrement=False),
    Column("regulation_era", Text),
    *_provenance(),
    CheckConstraint("year BETWEEN 1950 AND 2100", name="year_range"),
    _in("regulation_era", RegulationEra, "regulation_era"),
    _provider_check(),
    schema=REF,
)

circuit = Table(
    "circuit",
    metadata,
    Column("circuit_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("locality", Text),
    Column("country", Text),
    Column("latitude", Double),
    Column("longitude", Double),
    Column("timezone", Text),
    *_provenance(),
    _matches("circuit_id", SLUG_PATTERN, "circuit_id_slug"),
    CheckConstraint("latitude BETWEEN -90 AND 90", name="latitude_range"),
    CheckConstraint("longitude BETWEEN -180 AND 180", name="longitude_range"),
    _provider_check(),
    schema=REF,
)

circuit_layout = Table(
    "circuit_layout",
    metadata,
    Column("layout_id", Text, primary_key=True),
    Column("circuit_id", Text, ForeignKey(f"{REF}.circuit.circuit_id"), nullable=False),
    Column("name", Text, nullable=False),
    Column("valid_from_year", SmallInteger, nullable=False),
    Column("valid_to_year", SmallInteger),
    Column("length_m", Integer),
    Column("corners", SmallInteger),
    Column("pit_lane_length_m", Integer),
    Column("pit_speed_limit_kph", SmallInteger),
    *_provenance(),
    _matches("layout_id", SLUG_PATTERN, "layout_id_slug"),
    CheckConstraint(
        "valid_to_year IS NULL OR valid_to_year >= valid_from_year", name="year_order"
    ),
    CheckConstraint(
        "(length_m IS NULL OR length_m > 0) AND (corners IS NULL OR corners > 0) "
        "AND (pit_lane_length_m IS NULL OR pit_lane_length_m > 0) "
        "AND (pit_speed_limit_kph IS NULL OR pit_speed_limit_kph > 0)",
        name="positive_measures",
    ),
    _provider_check(),
    schema=REF,
)

team = Table(
    "team",
    metadata,
    Column("team_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("lineage_id", Text, nullable=False, index=True),
    *_provenance(),
    _matches("team_id", SLUG_PATTERN, "team_id_slug"),
    _matches("lineage_id", SLUG_PATTERN, "lineage_id_slug"),
    _provider_check(),
    schema=REF,
)

team_season = Table(
    "team_season",
    metadata,
    Column("team_id", Text, ForeignKey(f"{REF}.team.team_id"), nullable=False),
    Column("year", SmallInteger, ForeignKey(f"{REF}.season.year"), nullable=False),
    Column("display_name", Text, nullable=False),
    Column("power_unit", Text),
    *_provenance(),
    PrimaryKeyConstraint("team_id", "year"),
    _provider_check(),
    schema=REF,
)

driver = Table(
    "driver",
    metadata,
    Column("driver_id", Text, primary_key=True),
    Column("given_name", Text, nullable=False),
    Column("family_name", Text, nullable=False),
    Column("code", Text),
    Column("nationality", Text),
    Column("date_of_birth", Date),
    Column("permanent_number", SmallInteger),
    *_provenance(),
    _matches("driver_id", SLUG_PATTERN, "driver_id_slug"),
    _matches("code", "^[A-Z]{3}$", "code_format"),
    CheckConstraint("permanent_number BETWEEN 1 AND 99", name="permanent_number_range"),
    _provider_check(),
    schema=REF,
)

event = Table(
    "event",
    metadata,
    Column("event_id", Text, primary_key=True),
    Column("year", SmallInteger, ForeignKey(f"{REF}.season.year"), nullable=False),
    Column("round", SmallInteger, nullable=False),
    Column("name", Text, nullable=False),
    Column("circuit_id", Text, ForeignKey(f"{REF}.circuit.circuit_id"), nullable=False),
    Column("layout_id", Text, ForeignKey(f"{REF}.circuit_layout.layout_id")),
    Column("format", Text, nullable=False),
    _tstz("race_start_utc"),
    *_provenance(),
    UniqueConstraint("year", "round"),
    _matches("event_id", EVENT_ID_PATTERN, "event_id_format"),
    CheckConstraint("round BETWEEN 1 AND 99", name="round_range"),
    CheckConstraint(
        "event_id = year::text || '-' || lpad(round::text, 2, '0')", name="event_id_matches"
    ),
    _in("format", EventFormat, "format"),
    _provider_check(),
    schema=REF,
)

session = Table(
    "session",
    metadata,
    Column("session_id", Text, primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    Column("session_type", Text, nullable=False),
    Column("lifecycle", Text, nullable=False),
    Column("scheduled_date", Date),
    _tstz("start_utc"),
    _tstz("end_utc"),
    Column("start_utc_source", Text),
    *_provenance(),
    UniqueConstraint("event_id", "session_type"),
    _matches("session_id", SESSION_ID_PATTERN, "session_id_format"),
    CheckConstraint("session_id = event_id || '-' || session_type", name="session_id_matches"),
    _in("session_type", SessionType, "session_type"),
    _in("lifecycle", SessionLifecycle, "lifecycle"),
    CheckConstraint(
        "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc", name="time_order"
    ),
    _in("start_utc_source", Provider, "start_utc_source"),
    CheckConstraint(
        "start_utc IS NULL OR scheduled_date IS NULL "
        "OR scheduled_date = (start_utc AT TIME ZONE 'UTC')::date",
        name="date_matches_start",
    ),
    _provider_check(),
    schema=REF,
)

session_entry = Table(
    "session_entry",
    metadata,
    Column("session_id", Text, ForeignKey(f"{REF}.session.session_id"), nullable=False),
    Column("driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("team_id", Text, ForeignKey(f"{REF}.team.team_id"), nullable=False),
    Column("car_number", SmallInteger, nullable=False),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id"),
    UniqueConstraint("session_id", "car_number"),
    CheckConstraint("car_number BETWEEN 1 AND 99", name="car_number_range"),
    _provider_check(),
    schema=REF,
)

compound_allocation = Table(
    "compound_allocation",
    metadata,
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    Column("role", Text, nullable=False),
    Column("pirelli_compound", Text),
    Column("citation", Text, nullable=False),
    *_provenance(),
    PrimaryKeyConstraint("event_id", "role"),
    _in("role", NominalCompound, "role"),
    _matches("pirelli_compound", PIRELLI_COMPOUND_PATTERN, "pirelli_compound_format"),
    CheckConstraint("citation ~ 'https?://'", name="citation_has_url"),
    _provider_check(),
    schema=REF,
)

source_id_map = Table(
    "source_id_map",
    metadata,
    Column("provider", Text, nullable=False),
    Column("entity_type", Text, nullable=False),
    Column("external_id", Text, nullable=False),
    Column("apex_id", Text, nullable=False),
    Column(
        "ingestion_run_id",
        UUID(as_uuid=True),
        ForeignKey(f"{META}.ingestion_run.run_id"),
        nullable=False,
    ),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("provider", "entity_type", "external_id"),
    _in("provider", Provider, "provider"),
    _in("entity_type", EntityType, "entity_type"),
    schema=REF,
)

# ---------------------------------------------------------------------- timing


def _session_fk() -> Column[object]:
    return Column("session_id", Text, ForeignKey(f"{REF}.session.session_id"), nullable=False)


def _driver_fk(*, nullable: bool = False) -> Column[object]:
    return Column("driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=nullable)


def _non_negative(*columns: str) -> list[CheckConstraint]:
    return [CheckConstraint(f"{c} IS NULL OR {c} >= 0", name=f"{c}_non_negative") for c in columns]


session_result = Table(
    "session_result",
    metadata,
    _session_fk(),
    _driver_fk(),
    Column("car_number", SmallInteger, nullable=False),
    Column("position", SmallInteger),
    Column("points", Double),
    Column("number_of_laps", SmallInteger),
    Column("dnf", Boolean),
    Column("dns", Boolean),
    Column("dsq", Boolean),
    Column("duration_s", Double),
    Column("q1_s", Double),
    Column("q2_s", Double),
    Column("q3_s", Double),
    Column("gap_to_leader_s", Double),
    Column("laps_behind", SmallInteger),
    Column("gap_to_leader_raw", Text),
    Column("position_text", Text),
    Column("status_raw", Text),
    Column("grid", SmallInteger),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id"),
    CheckConstraint("car_number BETWEEN 1 AND 99", name="car_number_range"),
    CheckConstraint("position IS NULL OR position >= 1", name="position_positive"),
    *_non_negative("points", "number_of_laps", "duration_s", "q1_s", "q2_s", "q3_s"),
    *_non_negative("gap_to_leader_s", "grid"),
    _provider_check(),
    schema=TIMING,
)

starting_grid = Table(
    "starting_grid",
    metadata,
    _session_fk(),
    _driver_fk(),
    Column("car_number", SmallInteger, nullable=False),
    Column("position", SmallInteger, nullable=False),
    Column("qualifying_lap_s", Double),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id"),
    CheckConstraint("position >= 1", name="position_positive"),
    *_non_negative("qualifying_lap_s"),
    _provider_check(),
    schema=TIMING,
)

lap = Table(
    "lap",
    metadata,
    _session_fk(),
    _driver_fk(),
    Column("lap_number", SmallInteger, nullable=False),
    _tstz("start_utc"),
    Column("lap_time_s", Double),
    Column("sector1_s", Double),
    Column("sector2_s", Double),
    Column("sector3_s", Double),
    Column("speed_i1_kph", Double),
    Column("speed_i2_kph", Double),
    Column("speed_trap_kph", Double),
    Column("is_pit_out_lap", Boolean),
    Column("position", SmallInteger),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id", "lap_number"),
    CheckConstraint("lap_number >= 1", name="lap_number_positive"),
    CheckConstraint("position IS NULL OR position >= 1", name="position_positive"),
    *_non_negative("lap_time_s", "sector1_s", "sector2_s", "sector3_s"),
    _provider_check(),
    schema=TIMING,
)

stint = Table(
    "stint",
    metadata,
    _session_fk(),
    _driver_fk(),
    Column("stint_number", SmallInteger, nullable=False),
    Column("compound_raw", Text),
    Column("compound", Text),
    Column("lap_start", SmallInteger),
    Column("lap_end", SmallInteger),
    Column("tyre_age_at_start", SmallInteger),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id", "stint_number"),
    _in("compound", NominalCompound, "compound"),
    CheckConstraint(
        "lap_start IS NULL OR lap_end IS NULL OR lap_end >= lap_start - 1", name="lap_order"
    ),
    *_non_negative("tyre_age_at_start"),
    _provider_check(),
    schema=TIMING,
)

pit_stop = Table(
    "pit_stop",
    metadata,
    _session_fk(),
    _driver_fk(),
    _tstz("time_utc", nullable=False),
    Column("lap_number", SmallInteger),
    Column("lane_s", Double),
    Column("stationary_s", Double),
    Column("stop_number", SmallInteger),
    Column("time_local_raw", Text),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id", "time_utc"),
    CheckConstraint("stop_number IS NULL OR stop_number >= 1", name="stop_number_positive"),
    *_non_negative("lane_s", "stationary_s"),
    _provider_check(),
    schema=TIMING,
)

weather_sample = Table(
    "weather_sample",
    metadata,
    _session_fk(),
    _tstz("time_utc", nullable=False),
    Column("air_temp_c", Double),
    Column("track_temp_c", Double),
    Column("humidity_pct", Double),
    Column("pressure_mbar", Double),
    Column("rainfall", SmallInteger),
    Column("wind_direction_deg", SmallInteger),
    Column("wind_speed_ms", Double),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "time_utc"),
    *_non_negative("rainfall", "wind_speed_ms"),
    _provider_check(),
    schema=TIMING,
)

race_control_message = Table(
    "race_control_message",
    metadata,
    Column("message_id", UUID(as_uuid=True), primary_key=True),
    _session_fk(),
    _tstz("time_utc", nullable=False),
    Column("category", Text),
    Column("flag", Text),
    Column("scope", Text),
    Column("sector", SmallInteger),
    _driver_fk(nullable=True),
    Column("car_number", SmallInteger),
    Column("lap_number", SmallInteger),
    Column("qualifying_phase", SmallInteger),
    Column("message", Text, nullable=False),
    *_provenance(),
    _provider_check(),
    schema=TIMING,
)


# ------------------------------------------------------------------- telemetry

telemetry_manifest = Table(
    "telemetry_manifest",
    metadata,
    _session_fk(),
    Column("kind", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("provider_session_key", Integer, nullable=False),
    _tstz("span_start_utc", nullable=False),
    _tstz("span_end_utc", nullable=False),
    Column("window_minutes", SmallInteger, nullable=False),
    Column("windows_planned", Integer, nullable=False),
    Column("windows_cached", Integer, nullable=False, server_default=text("0")),
    Column("windows_empty", Integer, nullable=False, server_default=text("0")),
    Column("windows_failed", Integer, nullable=False, server_default=text("0")),
    Column("attempts", Integer, nullable=False, server_default=text("0")),
    Column("last_error", Text),
    Column("format_version", SmallInteger),
    Column("parquet_path", Text),
    Column("parquet_sha256", Text),
    Column("parquet_size_bytes", BigInteger),
    Column("row_count", Integer),
    Column("driver_count", SmallInteger),
    Column("drivers_expected", SmallInteger),
    _tstz("first_sample_utc"),
    _tstz("last_sample_utc"),
    Column("validation", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    _tstz("completed_at"),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "kind"),
    _in("kind", TelemetryKind, "kind"),
    _in("status", TelemetryStatus, "status"),
    CheckConstraint("span_end_utc > span_start_utc", name="span_order"),
    CheckConstraint("window_minutes >= 1", name="window_minutes_positive"),
    *_non_negative(
        "windows_planned",
        "windows_cached",
        "windows_empty",
        "windows_failed",
        "attempts",
        "parquet_size_bytes",
        "row_count",
        "driver_count",
        "drivers_expected",
    ),
    CheckConstraint(
        "windows_cached + windows_failed <= windows_planned", name="windows_consistent"
    ),
    CheckConstraint(
        "status <> 'complete' OR (parquet_path IS NOT NULL AND parquet_sha256 IS NOT NULL "
        "AND row_count IS NOT NULL AND format_version IS NOT NULL "
        "AND windows_cached = windows_planned AND windows_failed = 0)",
        name="complete_has_file",
    ),
    _provider_check(),
    schema=TIMING,
)

lap_telemetry = Table(
    "lap_telemetry",
    metadata,
    _session_fk(),
    _driver_fk(),
    Column("lap_number", SmallInteger, nullable=False),
    Column("samples", Integer, nullable=False),
    Column("max_gap_s", Double, nullable=False),
    Column("speed_min_kph", Double),
    Column("speed_mean_kph", Double),
    Column("speed_max_kph", Double),
    Column("throttle_mean_pct", Double),
    Column("full_throttle_frac", Double),
    Column("brake_frac", Double),
    Column("drs_open_frac", Double),
    Column("rpm_mean", Double),
    Column("rpm_max", Double),
    Column("gear_changes", SmallInteger),
    *_provenance(),
    PrimaryKeyConstraint("session_id", "driver_id", "lap_number"),
    ForeignKeyConstraint(
        ["session_id", "driver_id", "lap_number"],
        [f"{TIMING}.lap.session_id", f"{TIMING}.lap.driver_id", f"{TIMING}.lap.lap_number"],
    ),
    CheckConstraint("samples >= 1", name="samples_positive"),
    *_non_negative("max_gap_s", "gear_changes"),
    *[
        CheckConstraint(f"{c} IS NULL OR {c} BETWEEN 0 AND 1", name=f"{c}_fraction")
        for c in ("full_throttle_frac", "brake_frac", "drs_open_frac")
    ],
    _provider_check(),
    schema=TIMING,
)


# ------------------------------------------------------------------------ live

event_log = Table(
    "event_log",
    metadata,
    Column("season", SmallInteger, nullable=False),
    Column("event_id", UUID(as_uuid=True), nullable=False),
    _session_fk(),
    Column("event_type", Text, nullable=False),
    Column("schema_version", SmallInteger, nullable=False),
    _driver_fk(nullable=True),
    Column("lap", SmallInteger),
    _tstz("event_time_utc", nullable=False),
    _tstz("available_at_utc", nullable=False),
    _tstz("ingest_time_utc", nullable=False),
    Column("source_time", Text),
    Column("source_provider", Text, nullable=False),
    Column("source_endpoint", Text, nullable=False),
    Column("source_record_ref", Text),
    Column("source_sequence", BigInteger),
    Column("mode", Text, nullable=False),
    Column("quality", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("payload", JSONB, nullable=False),
    Column("payload_sha256", Text, nullable=False),
    Column("generator", Text, nullable=False),
    Column("generator_version", SmallInteger, nullable=False),
    Column(
        "ingestion_run_id",
        UUID(as_uuid=True),
        ForeignKey(f"{META}.ingestion_run.run_id"),
        nullable=False,
    ),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False, server_default=func.now()),
    PrimaryKeyConstraint("season", "event_id"),
    _in("event_type", EventType, "event_type"),
    _in("mode", EventMode, "mode"),
    _in("source_provider", Provider, "source_provider"),
    CheckConstraint("available_at_utc >= event_time_utc", name="available_after_event"),
    CheckConstraint("lap IS NULL OR lap >= 0", name="lap_non_negative"),
    CheckConstraint("season = CAST(substr(session_id, 1, 4) AS smallint)", name="season_matches"),
    schema=LIVE,
    postgresql_partition_by="LIST (season)",
)

Index("ix_event_log_session_id_event_time_utc", event_log.c.session_id, event_log.c.event_time_utc)

event_log_session = Table(
    "event_log_session",
    metadata,
    Column("session_id", Text, ForeignKey(f"{REF}.session.session_id"), primary_key=True),
    Column("generator", Text, nullable=False),
    Column("generator_version", SmallInteger, nullable=False),
    Column("event_count", Integer, nullable=False),
    Column("events_sha256", Text, nullable=False),
    Column("first_event_utc", TIMESTAMP(timezone=True)),
    Column("last_event_utc", TIMESTAMP(timezone=True)),
    Column("counts", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("findings", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column(
        "ingestion_run_id",
        UUID(as_uuid=True),
        ForeignKey(f"{META}.ingestion_run.run_id"),
        nullable=False,
    ),
    Column("generated_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("event_count >= 0", name="event_count_non_negative"),
    schema=LIVE,
)

replay_run = Table(
    "replay_run",
    metadata,
    Column("replay_run_id", UUID(as_uuid=True), primary_key=True),
    _session_fk(),
    Column("engine_version", SmallInteger, nullable=False),
    Column("generator_version", SmallInteger, nullable=False),
    Column("events_sha256", Text, nullable=False),
    Column("arrival_order", Text, nullable=False),
    Column("config", JSONB, nullable=False),
    Column("events_received", Integer, nullable=False),
    Column("stats", JSONB, nullable=False),
    Column("final_seq", Integer, nullable=False),
    Column("final_state_hash", Text, nullable=False),
    Column("checkpoints", JSONB, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False),
    Column("finished_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("final_seq >= 0 AND events_received >= 0", name="counts_non_negative"),
    schema=LIVE,
)


live_run = Table(
    "live_run",
    metadata,
    Column("run_id", UUID(as_uuid=True), primary_key=True),
    _session_fk(),
    Column("mode", Text, nullable=False),
    # A replay reads stored events, so it has no provider session.
    Column("provider_session_key", Integer),
    # Faults simulated on purpose; never for real live data.
    Column("faults", Text),
    Column("recording", Text),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False),
    Column("finished_at", TIMESTAMP(timezone=True)),
    Column("stats", JSONB, nullable=False),
    Column("problems", JSONB, nullable=False),
    Column("final_state_hash", Text),
    Column("events_sha256", Text),
    Column("code_version", Text, nullable=False),
    _in("mode", EventMode, "mode"),
    CheckConstraint("mode <> 'live' OR faults IS NULL", name="live_has_no_faults"),
    CheckConstraint(
        "mode = 'replay' OR provider_session_key IS NOT NULL", name="feed_has_session_key"
    ),
    Index("ix_live_run_started_at", "started_at"),
    schema=LIVE,
)

# What a run looks like now (Milestone 20). Rewritten about once a second.
run_board = Table(
    "run_board",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id"), primary_key=True),
    # Which race, for whom and how, as it was started.
    Column("request", JSONB(none_as_null=True), nullable=False),
    # Renewed while the run exists, even during a long calculation.
    Column("alive_at", TIMESTAMP(timezone=True), nullable=False),
    Column("built_at", TIMESTAMP(timezone=True)),
    Column("board", JSONB(none_as_null=True)),
    CheckConstraint("(board IS NULL) = (built_at IS NULL)", name="board_dated"),
    schema=LIVE,
)

# Every change of a run's events in the order received. Never rewritten.
live_event = Table(
    "live_event",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("received_at", TIMESTAMP(timezone=True), nullable=False),
    Column("change", Text, nullable=False),
    Column("event_id", UUID(as_uuid=True), nullable=False),
    Column("event_type", Text),
    Column("driver_id", Text),
    Column("lap", SmallInteger),
    Column("event_time_utc", TIMESTAMP(timezone=True)),
    Column("available_at_utc", TIMESTAMP(timezone=True)),
    Column("source_endpoint", Text),
    Column("quality", JSONB, nullable=False),
    Column("payload", JSONB(none_as_null=True)),
    Column("payload_sha256", Text),
    CheckConstraint("seq >= 1", name="seq_positive"),
    CheckConstraint(
        "(change = 'received' AND event_type IS NOT NULL AND event_time_utc IS NOT NULL"
        " AND payload IS NOT NULL AND payload_sha256 IS NOT NULL)"
        " OR (change = 'withdrawn' AND payload IS NULL)",
        name="change_complete",
    ),
    schema=LIVE,
)

# Alerts of a run: one row when raised, one when ended (Milestone 19). Never rewritten.
alert = Table(
    "alert",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column("change", Text, nullable=False),
    Column("at", TIMESTAMP(timezone=True), nullable=False),
    # The row that raised it.
    Column("alert_seq", Integer, nullable=False),
    Column("kind", Text, nullable=False),
    Column("about", Text, nullable=False),
    Column("driver_id", Text, ForeignKey(f"{REF}.driver.driver_id")),
    Column("urgency", Text, nullable=False),
    # Facts, predictions and data problems are never mixed up.
    Column("basis", Text, nullable=False),
    Column("lap", SmallInteger, nullable=False),
    Column("valid_until", TIMESTAMP(timezone=True)),
    Column("text", Text, nullable=False),
    Column("reason", Text, nullable=False),
    Column("detail", JSONB, nullable=False),
    Column(
        "recommendation_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.recommendation.recommendation_id"),
    ),
    ForeignKeyConstraint(["run_id", "alert_seq"], [f"{LIVE}.alert.run_id", f"{LIVE}.alert.seq"]),
    CheckConstraint("seq >= 1", name="seq_positive"),
    CheckConstraint(
        "(change = 'raised' AND alert_seq = seq) OR (change = 'ended' AND alert_seq < seq)",
        name="change_known",
    ),
    CheckConstraint(
        "kind IN ('pit_now', 'track_status', 'undercut_threat', 'undercut_chance',"
        " 'rival_stop', 'penalty', 'rain', 'pace_loss', 'data_problem')",
        name="kind_known",
    ),
    CheckConstraint("urgency IN ('act', 'watch', 'info')", name="urgency_known"),
    CheckConstraint("basis IN ('fact', 'prediction', 'data')", name="basis_known"),
    schema=LIVE,
)

# What became of each recommendation of a run (Milestone 19). Never rewritten.
advice_status = Table(
    "advice_status",
    metadata,
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id"), primary_key=True),
    Column("seq", Integer, primary_key=True),
    Column(
        "recommendation_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.recommendation.recommendation_id"),
        nullable=False,
    ),
    Column("status", Text, nullable=False),
    Column("at", TIMESTAMP(timezone=True), nullable=False),
    Column("reason", Text, nullable=False),
    # When the message arrived that called for it: ``at`` minus this is the delay.
    Column("asked_at", TIMESTAMP(timezone=True)),
    Column("valid_until", TIMESTAMP(timezone=True)),
    Column("act_by", TIMESTAMP(timezone=True)),
    CheckConstraint("seq >= 1", name="seq_positive"),
    CheckConstraint(
        "(status = 'in_force' AND asked_at IS NOT NULL AND asked_at <= at"
        " AND valid_until IS NOT NULL)"
        " OR (status IN ('replaced', 'followed', 'expired', 'withdrawn')"
        " AND asked_at IS NULL AND valid_until IS NULL AND act_by IS NULL)",
        name="status_complete",
    ),
    Index("ix_advice_status_recommendation_id", "recommendation_id"),
    schema=LIVE,
)


# ----------------------------------------------------------------- ml

feature_set = Table(
    "feature_set",
    metadata,
    Column("feature_set", Text, primary_key=True),
    Column("version", SmallInteger, primary_key=True),
    Column("description", Text, nullable=False),
    Column("columns", JSONB, nullable=False),
    Column("definition_sha256", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("version >= 1", name="version_positive"),
    schema=ML,
)

feature_file = Table(
    "feature_file",
    metadata,
    Column("feature_set", Text, primary_key=True),
    Column("version", SmallInteger, primary_key=True),
    Column("session_id", Text, ForeignKey(f"{REF}.session.session_id"), primary_key=True),
    Column("events_sha256", Text, nullable=False),
    Column("relative_path", Text, nullable=False),
    Column("sha256", Text, nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("row_count", Integer, nullable=False),
    Column("findings", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("leakage_checks", Integer, nullable=False),
    Column("code_version", Text, nullable=False),
    Column(
        "ingestion_run_id",
        UUID(as_uuid=True),
        ForeignKey(f"{META}.ingestion_run.run_id"),
        nullable=False,
    ),
    Column("built_at", TIMESTAMP(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["feature_set", "version"], [f"{ML}.feature_set.feature_set", f"{ML}.feature_set.version"]
    ),
    CheckConstraint("row_count >= 0 AND leakage_checks >= 0", name="counts_non_negative"),
    schema=ML,
)

model_version = Table(
    "model_version",
    metadata,
    Column("model_name", Text, primary_key=True),
    Column("version", SmallInteger, primary_key=True),
    Column("description", Text, nullable=False),
    Column("spec", JSONB, nullable=False),
    Column("config", JSONB, nullable=False),
    Column("config_sha256", Text, nullable=False),
    # Null for models built directly from the timing tables (no feature set).
    Column("feature_set", Text),
    Column("feature_set_version", SmallInteger),
    Column("training_data_sha256", Text, nullable=False),
    Column("training_files", Integer, nullable=False),
    Column("training_rows", Integer, nullable=False),
    Column("metrics", JSONB, nullable=False),
    Column("artefact_path", Text, nullable=False),
    Column("artefact_sha256", Text, nullable=False),
    # File name -> SHA-256 of files the loader reads beside the artefact (boosted trees);
    # null when there are none.
    Column("companion_sha256", JSONB(none_as_null=True)),
    Column("code_version", Text, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("mlflow_run_id", Text),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["feature_set", "feature_set_version"],
        [f"{ML}.feature_set.feature_set", f"{ML}.feature_set.version"],
    ),
    # The same configuration, data and code is registered once.
    UniqueConstraint("model_name", "config_sha256", "training_data_sha256", "code_version"),
    CheckConstraint("version >= 1", name="version_positive"),
    CheckConstraint("training_rows >= 0 AND training_files >= 0", name="counts_non_negative"),
    CheckConstraint(
        "(feature_set IS NULL) = (feature_set_version IS NULL)", name="feature_set_together"
    ),
    schema=ML,
)


# ----------------------------------------------------------- strategy

scenario = Table(
    "scenario",
    metadata,
    Column("scenario_id", UUID(as_uuid=True), primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("name", Text, nullable=False),
    # Per driver: list of [lap of the stop (0 = start), compound].
    Column("strategies", JSONB, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    _in("kind", ScenarioKind, "kind_valid"),
    schema=STRATEGY,
)

simulation_run = Table(
    "simulation_run",
    metadata,
    Column("simulation_run_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "scenario_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.scenario.scenario_id"),
        nullable=False,
    ),
    Column("engine_version", SmallInteger, nullable=False),
    # Component model name -> registered version (or "fitted" with its config).
    Column("model_versions", JSONB, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("iterations", Integer, nullable=False),
    Column("deterministic", Boolean, nullable=False),
    Column("setup_sha256", Text, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    Column("summary", JSONB, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False),
    Column("finished_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("iterations >= 1", name="iterations_positive"),
    schema=STRATEGY,
)


pit_window = Table(
    "pit_window",
    metadata,
    Column("pit_window_id", UUID(as_uuid=True), primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    # The race state: the end of this lap.
    Column("lap", SmallInteger, nullable=False),
    Column("focus_driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("rival_driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("kind", Text, nullable=False),
    Column("gap_s", Double, nullable=False),
    Column("earliest_lap", SmallInteger),
    Column("strongest_lap", SmallInteger),
    Column("latest_lap", SmallInteger),
    Column("rival_plan_lap", SmallInteger),
    # At the strongest lap (null when there is no window).
    Column("expected_gain_s", Double),
    Column("p_gain", Double),
    Column("traffic_risk", Double),
    Column("response_probability", Double),
    Column("response_risk", Double),
    # Every candidate lap: probabilities, gain and risks.
    Column("options", JSONB, nullable=False),
    Column("model_versions", JSONB, nullable=False),
    Column("engine_version", SmallInteger, nullable=False),
    Column("iterations", Integer, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    # Latest information the race state used (no later data entered it).
    Column("cutoff_utc", TIMESTAMP(timezone=True), nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    _in("kind", WindowKind, "kind_valid"),
    CheckConstraint("lap >= 1", name="lap_positive"),
    CheckConstraint("focus_driver_id <> rival_driver_id", name="two_cars"),
    CheckConstraint("iterations >= 1", name="iterations_positive"),
    CheckConstraint(
        "(earliest_lap IS NULL) = (strongest_lap IS NULL)"
        " AND (strongest_lap IS NULL) = (latest_lap IS NULL)",
        name="window_together",
    ),
    CheckConstraint(
        "earliest_lap IS NULL OR (lap < earliest_lap AND earliest_lap <= strongest_lap"
        " AND strongest_lap <= latest_lap)",
        name="window_ordered",
    ),
    CheckConstraint("p_gain IS NULL OR (p_gain >= 0 AND p_gain <= 1)", name="p_gain_range"),
    CheckConstraint(
        "traffic_risk IS NULL OR (traffic_risk >= 0 AND traffic_risk <= 1)",
        name="traffic_risk_range",
    ),
    CheckConstraint(
        "response_probability IS NULL OR (response_probability >= 0"
        " AND response_probability <= 1)",
        name="response_probability_range",
    ),
    schema=STRATEGY,
)
Index(
    "ix_pit_window_event_id_lap_focus_driver_id",
    pit_window.c.event_id,
    pit_window.c.lap,
    pit_window.c.focus_driver_id,
)

strategy_evaluation = Table(
    "strategy_evaluation",
    metadata,
    Column("strategy_evaluation_id", UUID(as_uuid=True), primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    # The race state: the end of this lap.
    Column("lap", SmallInteger, nullable=False),
    Column("driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("position", SmallInteger, nullable=False),
    Column("track_status", Text, nullable=False),
    Column("context", JSONB, nullable=False),
    # The chosen plan's next decision (null stop: stay out to the flag).
    Column("action", Text, nullable=False),
    Column("next_stop_lap", SmallInteger),
    Column("next_compound", Text),
    # Simulated outcome of the chosen plan.
    Column("expected_points", Double, nullable=False),
    Column("expected_position", Double, nullable=False),
    Column("p_gain", Double, nullable=False),
    Column("p_lose", Double, nullable=False),
    Column("worst_points", Double, nullable=False),
    Column("tied_options", SmallInteger, nullable=False),
    # Every finalist (the chosen plan first) and the changed assumptions.
    Column("options", JSONB, nullable=False),
    Column("sensitivity", JSONB, nullable=False),
    Column("model_versions", JSONB, nullable=False),
    Column("engine_version", SmallInteger, nullable=False),
    Column("iterations", Integer, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    # Latest information the race state used (no later data entered it).
    Column("cutoff_utc", TIMESTAMP(timezone=True), nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("lap >= 1", name="lap_positive"),
    CheckConstraint("position >= 1", name="position_positive"),
    CheckConstraint("iterations >= 1", name="iterations_positive"),
    CheckConstraint("tied_options >= 0", name="tied_options_range"),
    CheckConstraint("(next_stop_lap IS NULL) = (next_compound IS NULL)", name="stop_together"),
    CheckConstraint("next_stop_lap IS NULL OR next_stop_lap > lap", name="stop_after_lap"),
    CheckConstraint("p_gain >= 0 AND p_gain <= 1", name="p_gain_range"),
    CheckConstraint("p_lose >= 0 AND p_lose <= 1", name="p_lose_range"),
    schema=STRATEGY,
)
Index(
    "ix_strategy_evaluation_event_id_lap_driver_id",
    strategy_evaluation.c.event_id,
    strategy_evaluation.c.lap,
    strategy_evaluation.c.driver_id,
)

# One joint decision for two teammates at the end of a lap (Milestone 16).
team_evaluation = Table(
    "team_evaluation",
    metadata,
    Column("team_evaluation_id", UUID(as_uuid=True), primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    Column("lap", SmallInteger, nullable=False),
    Column("team_id", Text, ForeignKey(f"{REF}.team.team_id"), nullable=False),
    # Car 1 is the one ahead on the road.
    Column("driver_1_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("driver_2_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("track_status", Text, nullable=False),
    # The recommendation, and whether it differs from two separate decisions.
    Column("coordinated", Boolean, nullable=False),
    Column("kind", Text, nullable=False),
    Column("action_1", Text, nullable=False),
    Column("action_2", Text, nullable=False),
    # Simulated outcome.
    Column("team_points", Double, nullable=False),
    Column("gain", Double, nullable=False),
    Column("gain_se", Double, nullable=False),
    Column("change_1", Double, nullable=False),
    Column("change_2", Double, nullable=False),
    Column("driver_limit", Double, nullable=False),
    # Every finalist (the chosen pair first), the changed assumptions, the standings.
    Column("options", JSONB, nullable=False),
    Column("sensitivity", JSONB, nullable=False),
    Column("championship", JSONB, nullable=False),
    Column("model_versions", JSONB, nullable=False),
    Column("engine_version", SmallInteger, nullable=False),
    Column("iterations", Integer, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    # Latest information the race state used (no later data entered it).
    Column("cutoff_utc", TIMESTAMP(timezone=True), nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("lap >= 1", name="lap_positive"),
    CheckConstraint("driver_1_id <> driver_2_id", name="two_cars"),
    CheckConstraint("iterations >= 1", name="iterations_positive"),
    CheckConstraint("gain >= 0 AND gain_se >= 0", name="gain_range"),
    CheckConstraint("coordinated OR gain = 0", name="gain_needs_coordination"),
    CheckConstraint("driver_limit >= 0", name="driver_limit_range"),
    CheckConstraint(
        "change_1 >= -driver_limit AND change_2 >= -driver_limit", name="within_driver_limit"
    ),
    schema=STRATEGY,
)
Index(
    "ix_team_evaluation_event_id_lap_team_id",
    team_evaluation.c.event_id,
    team_evaluation.c.lap,
    team_evaluation.c.team_id,
)

# Advice given at one moment of a race (Milestone 17). Rows are never rewritten: a database
# trigger refuses updates of the first two tables; later findings go to recommendation_audit.
recommendation = Table(
    "recommendation",
    metadata,
    Column("recommendation_id", UUID(as_uuid=True), primary_key=True),
    # One replay or live run; the same race replayed again is another run.
    Column("run_id", UUID(as_uuid=True), nullable=False),
    _session_fk(),
    Column("mode", Text, nullable=False),
    Column("subject", Text, nullable=False),
    Column("team_id", Text, ForeignKey(f"{REF}.team.team_id"), nullable=True),
    # The car whose lap or situation started it; for a team its teammate follows.
    Column("driver_1_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("driver_2_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=True),
    Column("lap", SmallInteger, nullable=False),
    # Race time of the advice: nothing that became known later was used.
    Column("moment_utc", TIMESTAMP(timezone=True), nullable=False),
    Column("triggers", JSONB, nullable=False),
    Column("status", Text, nullable=False),
    Column("withheld_reason", Text, nullable=True),
    Column("action", Text, nullable=True),
    Column("expected_points", Double, nullable=True),
    # Section 11 of the specification. A null part has its reason in "unknown".
    Column("race_state", JSONB, nullable=False),
    Column("benefit", JSONB(none_as_null=True), nullable=True),
    Column("risk", JSONB(none_as_null=True), nullable=True),
    Column("uncertainty", JSONB(none_as_null=True), nullable=True),
    Column("competitors", JSONB, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    Column("reasons", JSONB, nullable=False),
    Column("change_conditions", JSONB, nullable=False),
    Column("versions", JSONB, nullable=False),
    Column("unknown", JSONB, nullable=False),
    Column("state_hash", Text, nullable=False),
    # Every event known at that moment, so that a later correction can be noticed.
    Column("inputs_sha256", Text, nullable=False),
    Column("content_sha256", Text, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("mode IN ('live', 'replay', 'simulated')", name="mode_known"),
    CheckConstraint("subject IN ('car', 'team')", name="subject_known"),
    CheckConstraint("(subject = 'team') = (team_id IS NOT NULL)", name="team_named"),
    CheckConstraint(
        "(subject = 'team') = (driver_2_id IS NOT NULL) AND driver_1_id <> driver_2_id",
        name="drivers_match_subject",
    ),
    CheckConstraint("lap >= 1", name="lap_positive"),
    CheckConstraint(
        "(status = 'issued' AND action IS NOT NULL AND withheld_reason IS NULL) OR "
        "(status = 'withheld' AND action IS NULL AND withheld_reason IS NOT NULL)",
        name="action_or_reason",
    ),
    schema=STRATEGY,
)
Index(
    "ix_recommendation_session_id_run_id_moment_utc",
    recommendation.c.session_id,
    recommendation.c.run_id,
    recommendation.c.moment_utc,
)

recommendation_alternative = Table(
    "recommendation_alternative",
    metadata,
    Column(
        "recommendation_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.recommendation.recommendation_id"),
        primary_key=True,
    ),
    # 1 = the recommended option.
    Column("rank", SmallInteger, primary_key=True),
    Column("action", Text, nullable=False),
    Column("plan", JSONB, nullable=False),
    Column("points", Double, nullable=False),
    Column("position", Double, nullable=False),
    Column("difference", Double, nullable=False),
    Column("standard_error", Double, nullable=False),
    Column("detail", JSONB, nullable=False),
    CheckConstraint("rank >= 1", name="rank_positive"),
    schema=STRATEGY,
)

recommendation_audit = Table(
    "recommendation_audit",
    metadata,
    Column("recommendation_audit_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "recommendation_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.recommendation.recommendation_id"),
        nullable=False,
    ),
    # inputs: is the information behind it still the same; outcome: what really happened.
    Column("check", Text, nullable=False),
    Column("result", Text, nullable=False),
    Column("detail", JSONB, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint(
        "(\"check\" = 'inputs' AND result IN ('unchanged', 'incomplete', 'changed')) OR "
        "(\"check\" = 'outcome' AND result IN ('same', 'different', 'not_comparable'))",
        name="result_known",
    ),
    schema=STRATEGY,
)
Index(
    "ix_recommendation_audit_recommendation_id",
    recommendation_audit.c.recommendation_id,
)

# One rival of a focus car at the end of a lap (Milestone 15). Facts, inferences and
# predictions are separate columns: a prediction can never be read as an observation.
ghost_scenario = Table(
    "ghost_scenario",
    metadata,
    # One ghost: a car's stops replaced from the end of one lap (Milestone 30). Never
    # rewritten: a revision or copy is a new row naming its parent.
    Column("ghost_scenario_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "parent_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.ghost_scenario.ghost_scenario_id"),
        nullable=True,
    ),
    _session_fk(),
    _driver_fk(),
    Column("branch_lap", SmallInteger, nullable=False),
    Column("world", Text, nullable=False),
    # The car's stops after the branch lap: list of [in-lap, compound].
    Column("plan", JSONB, nullable=False),
    # Rival move, safety-car stop, teammate and team order (Milestone 31); {} if none.
    Column("interventions", JSONB, nullable=False, server_default="{}"),
    Column("iterations", Integer, nullable=False),
    Column("seed", Integer, nullable=False),
    Column("name", Text, nullable=False),
    Column("scenario_version", SmallInteger, nullable=False),
    Column("definition_sha256", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    # The run it follows (Milestone 34); null for a ghost of a stored race.
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id")),
    CheckConstraint("branch_lap >= 1", name="branch_lap_positive"),
    CheckConstraint(
        "world IN ('hindsight', 'as_known_then', 'rivals_react', 'drawn_neutralisations',"
        " 'followed')",
        name="world_known",
    ),
    CheckConstraint("(world = 'followed') = (run_id IS NOT NULL)", name="followed_in_a_run"),
    CheckConstraint("iterations BETWEEN 1 AND 20000", name="iterations_in_range"),
    CheckConstraint("parent_id IS NULL OR parent_id <> ghost_scenario_id", name="not_own_parent"),
    schema=STRATEGY,
)
Index("ix_ghost_scenario_session_id", ghost_scenario.c.session_id)

ghost_result = Table(
    "ghost_result",
    metadata,
    # One calculation of a scenario. Simulated: always HYPOTHETICAL. Never rewritten.
    Column("ghost_result_id", UUID(as_uuid=True), primary_key=True),
    Column(
        "ghost_scenario_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.ghost_scenario.ghost_scenario_id"),
        nullable=False,
    ),
    Column("label", Text, nullable=False),
    # The race state branched from, and its fingerprint.
    Column("snapshot", JSONB, nullable=False),
    Column("snapshot_sha256", Text, nullable=False),
    Column("result", JSONB, nullable=False),
    Column("model_versions", JSONB, nullable=False),
    Column("engine_version", SmallInteger, nullable=False),
    Column("ghost_version", SmallInteger, nullable=False),
    Column("code_version", Text, nullable=False),
    Column("seconds", Double, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    # For a followed ghost: the lap and the race time up to which facts were known.
    Column("known_lap", SmallInteger),
    Column("known_at", TIMESTAMP(timezone=True)),
    CheckConstraint("label = 'HYPOTHETICAL'", name="label_hypothetical"),
    CheckConstraint("(known_lap IS NULL) = (known_at IS NULL)", name="known_complete"),
    CheckConstraint("seconds >= 0", name="seconds_non_negative"),
    schema=STRATEGY,
)
Index("ix_ghost_result_ghost_scenario_id", ghost_result.c.ghost_scenario_id)

# A ghost asked for in a run (Milestone 34). Whoever wants one adds a row; the run reads it,
# says what became of it, and ends it when asked. It carries nothing else into a run.
ghost_follow = Table(
    "ghost_follow",
    metadata,
    Column("ghost_follow_id", UUID(as_uuid=True), primary_key=True),
    Column("run_id", UUID(as_uuid=True), ForeignKey(f"{LIVE}.live_run.run_id"), nullable=False),
    _driver_fk(),
    # As typed: "now:hard", "25:hard,41:soft" or "none".
    Column("plan", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("asked_at", TIMESTAMP(timezone=True), nullable=False),
    Column("stop_asked", Boolean, nullable=False, server_default="false"),
    Column("status", Text, nullable=False),
    # Why it was refused or has ended, or what it is waiting for.
    Column("reason", Text),
    Column(
        "ghost_scenario_id",
        UUID(as_uuid=True),
        ForeignKey(f"{STRATEGY}.ghost_scenario.ghost_scenario_id"),
    ),
    Column("changed_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("status IN ('asked', 'following', 'refused', 'ended')", name="status_known"),
    CheckConstraint(
        "status NOT IN ('refused', 'ended') OR reason IS NOT NULL", name="end_has_reason"
    ),
    CheckConstraint(
        "status <> 'following' OR ghost_scenario_id IS NOT NULL", name="following_has_scenario"
    ),
    schema=LIVE,
)
Index("ix_ghost_follow_run_id", ghost_follow.c.run_id)

competitor_profile = Table(
    "competitor_profile",
    metadata,
    Column("competitor_profile_id", UUID(as_uuid=True), primary_key=True),
    Column("event_id", Text, ForeignKey(f"{REF}.event.event_id"), nullable=False),
    Column("lap", SmallInteger, nullable=False),
    Column("focus_driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("driver_id", Text, ForeignKey(f"{REF}.driver.driver_id"), nullable=False),
    Column("position", SmallInteger, nullable=False),
    Column("track_status", Text, nullable=False),
    # Predictions, repeated from the JSON for queries.
    Column("p_stop_5", Double, nullable=False),
    Column("next_stop_lap", SmallInteger),
    Column("facts", JSONB, nullable=False),
    Column("inferences", JSONB, nullable=False),
    Column("predictions", JSONB, nullable=False),
    Column("unknown", JSONB, nullable=False),
    Column("model_versions", JSONB, nullable=False),
    Column("assumptions", JSONB, nullable=False),
    # Latest information the profile used (no later data entered it).
    Column("cutoff_utc", TIMESTAMP(timezone=True), nullable=False),
    Column("code_version", Text, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), nullable=False),
    CheckConstraint("lap >= 1", name="lap_positive"),
    CheckConstraint("position >= 1", name="position_positive"),
    CheckConstraint("focus_driver_id <> driver_id", name="two_cars"),
    CheckConstraint("p_stop_5 >= 0 AND p_stop_5 <= 1", name="p_stop_5_range"),
    CheckConstraint("next_stop_lap IS NULL OR next_stop_lap > lap", name="stop_after_lap"),
    schema=STRATEGY,
)
Index(
    "ix_competitor_profile_event_id_lap_driver_id",
    competitor_profile.c.event_id,
    competitor_profile.c.lap,
    competitor_profile.c.driver_id,
)


__all__ = [
    "LIVE",
    "META",
    "ML",
    "NAMING_CONVENTION",
    "REF",
    "SCHEMAS",
    "STRATEGY",
    "TIMING",
    "RunStatus",
    "ScenarioKind",
    "Severity",
    "TelemetryStatus",
    "WindowKind",
    "competitor_profile",
    "ghost_follow",
    "ghost_result",
    "ghost_scenario",
    "metadata",
]
