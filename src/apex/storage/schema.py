"""PostgreSQL table definitions (SQLAlchemy Core).

These definitions are the reference the migrations must match; an integration test
fails if they drift apart. Value sets are ``text`` columns with ``CHECK``
constraints generated from the domain enums, so the database and the code share one
vocabulary. Column meanings are documented in ``docs/data_dictionary/``.

Schemas created so far: ``ref`` (reference data) and ``meta`` (provenance and data
quality). Others are added by the milestones that need them.
"""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    Date,
    Double,
    ForeignKey,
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
    NominalCompound,
    Provider,
    RegulationEra,
    SessionLifecycle,
    SessionType,
)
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
SCHEMAS = (REF, META)

metadata = MetaData(naming_convention=NAMING_CONVENTION)


class RunStatus(StrEnum):
    """Status of an ingestion run."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"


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
    *_provenance(),
    UniqueConstraint("event_id", "session_type"),
    _matches("session_id", SESSION_ID_PATTERN, "session_id_format"),
    CheckConstraint("session_id = event_id || '-' || session_type", name="session_id_matches"),
    _in("session_type", SessionType, "session_type"),
    _in("lifecycle", SessionLifecycle, "lifecycle"),
    CheckConstraint(
        "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc", name="time_order"
    ),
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

__all__ = [
    "META",
    "NAMING_CONVENTION",
    "REF",
    "SCHEMAS",
    "RunStatus",
    "Severity",
    "metadata",
]
