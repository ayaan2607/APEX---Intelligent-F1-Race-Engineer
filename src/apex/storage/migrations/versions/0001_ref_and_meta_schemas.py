"""Create the ref (reference data) and meta (provenance, data quality) schemas.

Revision ID: 0001
Revises:
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.execute("CREATE SCHEMA meta")
    op.execute("CREATE SCHEMA ref")
    op.create_table(
        "ingestion_run",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("pipeline", sa.Text(), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("finished_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "stats",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'partial', 'failed')",
            name=op.f("ck_ingestion_run_status"),
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name=op.f("ck_ingestion_run_finish_order"),
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_ingestion_run")),
        schema="meta",
    )
    op.create_table(
        "data_quality_issue",
        sa.Column("issue_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_key", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rule", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
        sa.Column("detected_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("resolved_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'error')", name=op.f("ck_data_quality_issue_severity")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_data_quality_issue_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("issue_id", name=op.f("pk_data_quality_issue")),
        schema="meta",
    )
    op.create_table(
        "raw_artifact",
        sa.Column("artifact_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column(
            "request_params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("storage_path", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("fetched_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=True),
        sa.Column("licence_note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_raw_artifact_provider"),
        ),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_raw_artifact_sha256_hex")),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_raw_artifact_size_non_negative")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_raw_artifact_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("artifact_id", name=op.f("pk_raw_artifact")),
        schema="meta",
    )
    op.create_index(
        op.f("ix_raw_artifact_sha256"), "raw_artifact", ["sha256"], unique=False, schema="meta"
    )
    op.create_table(
        "circuit",
        sa.Column("circuit_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("locality", sa.Text(), nullable=True),
        sa.Column("country", sa.Text(), nullable=True),
        sa.Column("latitude", sa.Double(), nullable=True),
        sa.Column("longitude", sa.Double(), nullable=True),
        sa.Column("timezone", sa.Text(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "circuit_id ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name=op.f("ck_circuit_circuit_id_slug")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_circuit_source_provider"),
        ),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name=op.f("ck_circuit_latitude_range")),
        sa.CheckConstraint(
            "longitude BETWEEN -180 AND 180", name=op.f("ck_circuit_longitude_range")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_circuit_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("circuit_id", name=op.f("pk_circuit")),
        schema="ref",
    )
    op.create_table(
        "driver",
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("given_name", sa.Text(), nullable=False),
        sa.Column("family_name", sa.Text(), nullable=False),
        sa.Column("code", sa.Text(), nullable=True),
        sa.Column("nationality", sa.Text(), nullable=True),
        sa.Column("date_of_birth", sa.Date(), nullable=True),
        sa.Column("permanent_number", sa.SmallInteger(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("code ~ '^[A-Z]{3}$'", name=op.f("ck_driver_code_format")),
        sa.CheckConstraint(
            "driver_id ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name=op.f("ck_driver_driver_id_slug")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_driver_source_provider"),
        ),
        sa.CheckConstraint(
            "permanent_number BETWEEN 1 AND 99", name=op.f("ck_driver_permanent_number_range")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_driver_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("driver_id", name=op.f("pk_driver")),
        schema="ref",
    )
    op.create_table(
        "season",
        sa.Column("year", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("regulation_era", sa.Text(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "regulation_era IN ('2017-2021', '2022-2025', '2026-')",
            name=op.f("ck_season_regulation_era"),
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_season_source_provider"),
        ),
        sa.CheckConstraint("year BETWEEN 1950 AND 2100", name=op.f("ck_season_year_range")),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_season_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("year", name=op.f("pk_season")),
        schema="ref",
    )
    op.create_table(
        "source_id_map",
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("apex_id", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entity_type IN ('circuit', 'driver', 'team', 'event', 'session')",
            name=op.f("ck_source_id_map_entity_type"),
        ),
        sa.CheckConstraint(
            "provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_source_id_map_provider"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_source_id_map_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint(
            "provider", "entity_type", "external_id", name=op.f("pk_source_id_map")
        ),
        schema="ref",
    )
    op.create_table(
        "team",
        sa.Column("team_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("lineage_id", sa.Text(), nullable=False),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lineage_id ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name=op.f("ck_team_lineage_id_slug")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_team_source_provider"),
        ),
        sa.CheckConstraint(
            "team_id ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name=op.f("ck_team_team_id_slug")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_team_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("team_id", name=op.f("pk_team")),
        schema="ref",
    )
    op.create_index(op.f("ix_team_lineage_id"), "team", ["lineage_id"], unique=False, schema="ref")
    op.create_table(
        "circuit_layout",
        sa.Column("layout_id", sa.Text(), nullable=False),
        sa.Column("circuit_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("valid_from_year", sa.SmallInteger(), nullable=False),
        sa.Column("valid_to_year", sa.SmallInteger(), nullable=True),
        sa.Column("length_m", sa.Integer(), nullable=True),
        sa.Column("corners", sa.SmallInteger(), nullable=True),
        sa.Column("pit_lane_length_m", sa.Integer(), nullable=True),
        sa.Column("pit_speed_limit_kph", sa.SmallInteger(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "layout_id ~ '^[a-z0-9]+(_[a-z0-9]+)*$'", name=op.f("ck_circuit_layout_layout_id_slug")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_circuit_layout_source_provider"),
        ),
        sa.CheckConstraint(
            "(length_m IS NULL OR length_m > 0) AND (corners IS NULL OR corners > 0) AND (pit_lane_length_m IS NULL OR pit_lane_length_m > 0) AND (pit_speed_limit_kph IS NULL OR pit_speed_limit_kph > 0)",
            name=op.f("ck_circuit_layout_positive_measures"),
        ),
        sa.CheckConstraint(
            "valid_to_year IS NULL OR valid_to_year >= valid_from_year",
            name=op.f("ck_circuit_layout_year_order"),
        ),
        sa.ForeignKeyConstraint(
            ["circuit_id"],
            ["ref.circuit.circuit_id"],
            name=op.f("fk_circuit_layout_circuit_id_circuit"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_circuit_layout_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("layout_id", name=op.f("pk_circuit_layout")),
        schema="ref",
    )
    op.create_table(
        "team_season",
        sa.Column("team_id", sa.Text(), nullable=False),
        sa.Column("year", sa.SmallInteger(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("power_unit", sa.Text(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_team_season_source_provider"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_team_season_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["ref.team.team_id"], name=op.f("fk_team_season_team_id_team")
        ),
        sa.ForeignKeyConstraint(
            ["year"], ["ref.season.year"], name=op.f("fk_team_season_year_season")
        ),
        sa.PrimaryKeyConstraint("team_id", "year", name=op.f("pk_team_season")),
        schema="ref",
    )
    op.create_table(
        "event",
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("year", sa.SmallInteger(), nullable=False),
        sa.Column("round", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("circuit_id", sa.Text(), nullable=False),
        sa.Column("layout_id", sa.Text(), nullable=True),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("race_start_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_id = year::text || '-' || lpad(round::text, 2, '0')",
            name=op.f("ck_event_event_id_matches"),
        ),
        sa.CheckConstraint("event_id ~ '^\\d{4}-\\d{2}$'", name=op.f("ck_event_event_id_format")),
        sa.CheckConstraint(
            "format IN ('conventional', 'sprint_2021', 'sprint_shootout', 'sprint_qualifying')",
            name=op.f("ck_event_format"),
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_event_source_provider"),
        ),
        sa.CheckConstraint("round BETWEEN 1 AND 99", name=op.f("ck_event_round_range")),
        sa.ForeignKeyConstraint(
            ["circuit_id"], ["ref.circuit.circuit_id"], name=op.f("fk_event_circuit_id_circuit")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_event_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["layout_id"],
            ["ref.circuit_layout.layout_id"],
            name=op.f("fk_event_layout_id_circuit_layout"),
        ),
        sa.ForeignKeyConstraint(["year"], ["ref.season.year"], name=op.f("fk_event_year_season")),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_event")),
        sa.UniqueConstraint("year", "round", name=op.f("uq_event_year_round")),
        schema="ref",
    )
    op.create_table(
        "compound_allocation",
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("pirelli_compound", sa.Text(), nullable=True),
        sa.Column("citation", sa.Text(), nullable=False),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "citation ~ 'https?://'", name=op.f("ck_compound_allocation_citation_has_url")
        ),
        sa.CheckConstraint(
            "pirelli_compound ~ '^(C[0-6]|HYPERSOFT|ULTRASOFT|SUPERSOFT|SOFT|MEDIUM|HARD|SUPERHARD|INTERMEDIATE|WET)$'",
            name=op.f("ck_compound_allocation_pirelli_compound_format"),
        ),
        sa.CheckConstraint(
            "role IN ('soft', 'medium', 'hard', 'intermediate', 'wet')",
            name=op.f("ck_compound_allocation_role"),
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_compound_allocation_source_provider"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["ref.event.event_id"],
            name=op.f("fk_compound_allocation_event_id_event"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_compound_allocation_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("event_id", "role", name=op.f("pk_compound_allocation")),
        schema="ref",
    )
    op.create_table(
        "session",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("session_type", sa.Text(), nullable=False),
        sa.Column("lifecycle", sa.Text(), nullable=False),
        sa.Column("start_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("end_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lifecycle IN ('scheduled', 'completed', 'cancelled')",
            name=op.f("ck_session_lifecycle"),
        ),
        sa.CheckConstraint(
            "session_id = event_id || '-' || session_type",
            name=op.f("ck_session_session_id_matches"),
        ),
        sa.CheckConstraint(
            "session_id ~ '^\\d{4}-\\d{2}-(FP1|FP2|FP3|SQ|S|Q|R)$'",
            name=op.f("ck_session_session_id_format"),
        ),
        sa.CheckConstraint(
            "session_type IN ('FP1', 'FP2', 'FP3', 'SQ', 'S', 'Q', 'R')",
            name=op.f("ck_session_session_type"),
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_session_source_provider"),
        ),
        sa.CheckConstraint(
            "start_utc IS NULL OR end_utc IS NULL OR end_utc >= start_utc",
            name=op.f("ck_session_time_order"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["ref.event.event_id"], name=op.f("fk_session_event_id_event")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_session_ingestion_run_id_ingestion_run"),
        ),
        sa.PrimaryKeyConstraint("session_id", name=op.f("pk_session")),
        sa.UniqueConstraint(
            "event_id", "session_type", name=op.f("uq_session_event_id_session_type")
        ),
        schema="ref",
    )
    op.create_table(
        "session_entry",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("team_id", sa.Text(), nullable=False),
        sa.Column("car_number", sa.SmallInteger(), nullable=False),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_session_entry_source_provider"),
        ),
        sa.CheckConstraint(
            "car_number BETWEEN 1 AND 99", name=op.f("ck_session_entry_car_number_range")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_session_entry_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_session_entry_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_session_entry_session_id_session"),
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["ref.team.team_id"], name=op.f("fk_session_entry_team_id_team")
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", name=op.f("pk_session_entry")),
        sa.UniqueConstraint(
            "session_id", "car_number", name=op.f("uq_session_entry_session_id_car_number")
        ),
        schema="ref",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("session_entry", schema="ref")
    op.drop_table("session", schema="ref")
    op.drop_table("compound_allocation", schema="ref")
    op.drop_table("event", schema="ref")
    op.drop_table("team_season", schema="ref")
    op.drop_table("circuit_layout", schema="ref")
    op.drop_index(op.f("ix_team_lineage_id"), table_name="team", schema="ref")
    op.drop_table("team", schema="ref")
    op.drop_table("source_id_map", schema="ref")
    op.drop_table("season", schema="ref")
    op.drop_table("driver", schema="ref")
    op.drop_table("circuit", schema="ref")
    op.drop_index(op.f("ix_raw_artifact_sha256"), table_name="raw_artifact", schema="meta")
    op.drop_table("raw_artifact", schema="meta")
    op.drop_table("data_quality_issue", schema="meta")
    op.drop_table("ingestion_run", schema="meta")
    op.execute("DROP SCHEMA ref")
    op.execute("DROP SCHEMA meta")
