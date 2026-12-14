"""Create the live schema: canonical event log, its per-session manifest, replay runs.

``live.event_log`` holds canonical events (historical replay events now, live events
later), partitioned by season: one partition per season 2018-2026 and a default
partition for any other. ``live.event_log_session`` records what was generated per
session and a hash of it; ``live.replay_run`` records each replay through the race
state engine with its final state hash.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14 23:04:09.873817
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | None = None
depends_on: str | None = None


PARTITION_SEASONS = range(2018, 2027)


def upgrade() -> None:
    """Apply this migration."""
    op.execute("CREATE SCHEMA live")
    op.create_table(
        "event_log",
        sa.Column("season", sa.SmallInteger(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=True),
        sa.Column("lap", sa.SmallInteger(), nullable=True),
        sa.Column("event_time_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("available_at_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("ingest_time_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("source_time", sa.Text(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("source_endpoint", sa.Text(), nullable=False),
        sa.Column("source_record_ref", sa.Text(), nullable=True),
        sa.Column("source_sequence", sa.BigInteger(), nullable=True),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column(
            "quality",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload_sha256", sa.Text(), nullable=False),
        sa.Column("generator", sa.Text(), nullable=False),
        sa.Column("generator_version", sa.SmallInteger(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "event_type IN ('session_status_changed', 'track_status_changed', 'race_control_message', 'lap_completed', 'sector_completed', 'position_changed', 'interval_update', 'pit_entry', 'pit_exit', 'stint_started', 'penalty_issued', 'penalty_served', 'car_retired', 'weather_observed', 'overtake', 'telemetry_batch', 'data_gap_detected', 'heartbeat')",
            name=op.f("ck_event_log_event_type"),
        ),
        sa.CheckConstraint(
            "mode IN ('live', 'replay', 'simulated')", name=op.f("ck_event_log_mode")
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_event_log_source_provider"),
        ),
        sa.CheckConstraint(
            "available_at_utc >= event_time_utc", name=op.f("ck_event_log_available_after_event")
        ),
        sa.CheckConstraint("lap IS NULL OR lap >= 0", name=op.f("ck_event_log_lap_non_negative")),
        sa.CheckConstraint(
            "season = CAST(substr(session_id, 1, 4) AS smallint)",
            name=op.f("ck_event_log_season_matches"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_event_log_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_event_log_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_event_log_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("season", "event_id", name=op.f("pk_event_log")),
        schema="live",
        postgresql_partition_by="LIST (season)",
    )
    for season in PARTITION_SEASONS:
        op.execute(
            f"CREATE TABLE live.event_log_y{season} PARTITION OF live.event_log "
            f"FOR VALUES IN ({season})"
        )
    op.execute("CREATE TABLE live.event_log_default PARTITION OF live.event_log DEFAULT")
    op.create_index(
        "ix_event_log_session_id_event_time_utc",
        "event_log",
        ["session_id", "event_time_utc"],
        unique=False,
        schema="live",
    )
    op.create_table(
        "event_log_session",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("generator", sa.Text(), nullable=False),
        sa.Column("generator_version", sa.SmallInteger(), nullable=False),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("events_sha256", sa.Text(), nullable=False),
        sa.Column("first_event_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_event_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column(
            "counts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "findings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column("generated_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_count >= 0", name=op.f("ck_event_log_session_event_count_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_event_log_session_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_event_log_session_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("session_id", name=op.f("pk_event_log_session")),
        schema="live",
    )
    op.create_table(
        "replay_run",
        sa.Column("replay_run_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("generator_version", sa.SmallInteger(), nullable=False),
        sa.Column("events_sha256", sa.Text(), nullable=False),
        sa.Column("arrival_order", sa.Text(), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("events_received", sa.Integer(), nullable=False),
        sa.Column("stats", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("final_seq", sa.Integer(), nullable=False),
        sa.Column("final_state_hash", sa.Text(), nullable=False),
        sa.Column("checkpoints", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("finished_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "final_seq >= 0 AND events_received >= 0",
            name=op.f("ck_replay_run_counts_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_replay_run_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("replay_run_id", name=op.f("pk_replay_run")),
        schema="live",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("replay_run", schema="live")
    op.drop_table("event_log_session", schema="live")
    op.drop_index("ix_event_log_session_id_event_time_utc", table_name="event_log", schema="live")
    op.drop_table("event_log", schema="live")  # drops its partitions too
    op.execute("DROP SCHEMA live")
