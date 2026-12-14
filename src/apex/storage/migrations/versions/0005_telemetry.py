"""Telemetry download manifest and per-lap telemetry aggregates.

``timing.telemetry_manifest`` records, per session and telemetry stream, the planned
download windows, progress, validation results and the Parquet file it produced.
``timing.lap_telemetry`` holds per-lap aggregates computed from car data.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14 21:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.create_table(
        "telemetry_manifest",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("provider_session_key", sa.Integer(), nullable=False),
        sa.Column("span_start_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("span_end_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("window_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("windows_planned", sa.Integer(), nullable=False),
        sa.Column("windows_cached", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("windows_empty", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("windows_failed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("format_version", sa.SmallInteger(), nullable=True),
        sa.Column("parquet_path", sa.Text(), nullable=True),
        sa.Column("parquet_sha256", sa.Text(), nullable=True),
        sa.Column("parquet_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("driver_count", sa.SmallInteger(), nullable=True),
        sa.Column("drivers_expected", sa.SmallInteger(), nullable=True),
        sa.Column("first_sample_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_sample_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "validation",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("completed_at", postgresql.TIMESTAMP(timezone=True), nullable=True),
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
            "kind IN ('car_data', 'location')", name=op.f("ck_telemetry_manifest_kind")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_telemetry_manifest_source_provider"),
        ),
        sa.CheckConstraint(
            "status <> 'complete' OR (parquet_path IS NOT NULL AND parquet_sha256 IS NOT NULL AND row_count IS NOT NULL AND format_version IS NOT NULL AND windows_cached = windows_planned AND windows_failed = 0)",
            name=op.f("ck_telemetry_manifest_complete_has_file"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'partial', 'failed', 'complete')",
            name=op.f("ck_telemetry_manifest_status"),
        ),
        sa.CheckConstraint(
            "attempts IS NULL OR attempts >= 0",
            name=op.f("ck_telemetry_manifest_attempts_non_negative"),
        ),
        sa.CheckConstraint(
            "driver_count IS NULL OR driver_count >= 0",
            name=op.f("ck_telemetry_manifest_driver_count_non_negative"),
        ),
        sa.CheckConstraint(
            "drivers_expected IS NULL OR drivers_expected >= 0",
            name=op.f("ck_telemetry_manifest_drivers_expected_non_negative"),
        ),
        sa.CheckConstraint(
            "parquet_size_bytes IS NULL OR parquet_size_bytes >= 0",
            name=op.f("ck_telemetry_manifest_parquet_size_bytes_non_negative"),
        ),
        sa.CheckConstraint(
            "row_count IS NULL OR row_count >= 0",
            name=op.f("ck_telemetry_manifest_row_count_non_negative"),
        ),
        sa.CheckConstraint(
            "span_end_utc > span_start_utc", name=op.f("ck_telemetry_manifest_span_order")
        ),
        sa.CheckConstraint(
            "window_minutes >= 1", name=op.f("ck_telemetry_manifest_window_minutes_positive")
        ),
        sa.CheckConstraint(
            "windows_cached + windows_failed <= windows_planned",
            name=op.f("ck_telemetry_manifest_windows_consistent"),
        ),
        sa.CheckConstraint(
            "windows_cached IS NULL OR windows_cached >= 0",
            name=op.f("ck_telemetry_manifest_windows_cached_non_negative"),
        ),
        sa.CheckConstraint(
            "windows_empty IS NULL OR windows_empty >= 0",
            name=op.f("ck_telemetry_manifest_windows_empty_non_negative"),
        ),
        sa.CheckConstraint(
            "windows_failed IS NULL OR windows_failed >= 0",
            name=op.f("ck_telemetry_manifest_windows_failed_non_negative"),
        ),
        sa.CheckConstraint(
            "windows_planned IS NULL OR windows_planned >= 0",
            name=op.f("ck_telemetry_manifest_windows_planned_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_telemetry_manifest_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_telemetry_manifest_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("session_id", "kind", name=op.f("pk_telemetry_manifest")),
        schema="timing",
    )
    op.create_table(
        "lap_telemetry",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("lap_number", sa.SmallInteger(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("max_gap_s", sa.Double(), nullable=False),
        sa.Column("speed_min_kph", sa.Double(), nullable=True),
        sa.Column("speed_mean_kph", sa.Double(), nullable=True),
        sa.Column("speed_max_kph", sa.Double(), nullable=True),
        sa.Column("throttle_mean_pct", sa.Double(), nullable=True),
        sa.Column("full_throttle_frac", sa.Double(), nullable=True),
        sa.Column("brake_frac", sa.Double(), nullable=True),
        sa.Column("drs_open_frac", sa.Double(), nullable=True),
        sa.Column("rpm_mean", sa.Double(), nullable=True),
        sa.Column("rpm_max", sa.Double(), nullable=True),
        sa.Column("gear_changes", sa.SmallInteger(), nullable=True),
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
            name=op.f("ck_lap_telemetry_source_provider"),
        ),
        sa.CheckConstraint(
            "brake_frac IS NULL OR brake_frac BETWEEN 0 AND 1",
            name=op.f("ck_lap_telemetry_brake_frac_fraction"),
        ),
        sa.CheckConstraint(
            "drs_open_frac IS NULL OR drs_open_frac BETWEEN 0 AND 1",
            name=op.f("ck_lap_telemetry_drs_open_frac_fraction"),
        ),
        sa.CheckConstraint(
            "full_throttle_frac IS NULL OR full_throttle_frac BETWEEN 0 AND 1",
            name=op.f("ck_lap_telemetry_full_throttle_frac_fraction"),
        ),
        sa.CheckConstraint(
            "gear_changes IS NULL OR gear_changes >= 0",
            name=op.f("ck_lap_telemetry_gear_changes_non_negative"),
        ),
        sa.CheckConstraint(
            "max_gap_s IS NULL OR max_gap_s >= 0",
            name=op.f("ck_lap_telemetry_max_gap_s_non_negative"),
        ),
        sa.CheckConstraint("samples >= 1", name=op.f("ck_lap_telemetry_samples_positive")),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_lap_telemetry_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_lap_telemetry_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id", "driver_id", "lap_number"],
            ["timing.lap.session_id", "timing.lap.driver_id", "timing.lap.lap_number"],
            name=op.f("fk_lap_telemetry_session_id_driver_id_lap_number_lap"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_lap_telemetry_session_id_session"),
        ),
        sa.PrimaryKeyConstraint(
            "session_id", "driver_id", "lap_number", name=op.f("pk_lap_telemetry")
        ),
        schema="timing",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("lap_telemetry", schema="timing")
    op.drop_table("telemetry_manifest", schema="timing")
