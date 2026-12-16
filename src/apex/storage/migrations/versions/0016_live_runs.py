"""Live schema: live runs and the events they received.

``live.live_run`` describes one run of live mode: how the data arrived (from OpenF1, from the
simulator or from a recording), what was wrong with it and how the race ended.
``live.live_event`` keeps every change of the run's events in the order received. It is
separate from ``live.event_log``, which holds the settled history, and is never rewritten.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-16 18:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "live_run",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("provider_session_key", sa.Integer(), nullable=False),
        sa.Column("faults", sa.Text(), nullable=True),
        sa.Column("recording", sa.Text(), nullable=True),
        sa.Column("started_at", when, nullable=False),
        sa.Column("finished_at", when, nullable=True),
        sa.Column("stats", jsonb, nullable=False),
        sa.Column("problems", jsonb, nullable=False),
        sa.Column("final_state_hash", sa.Text(), nullable=True),
        sa.Column("events_sha256", sa.Text(), nullable=True),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "mode IN ('live', 'replay', 'simulated')", name=op.f("ck_live_run_mode")
        ),
        sa.CheckConstraint(
            "mode <> 'live' OR faults IS NULL", name=op.f("ck_live_run_live_has_no_faults")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_live_run_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_live_run")),
        schema="live",
    )
    op.create_index(
        "ix_live_run_started_at", "live_run", ["started_at"], unique=False, schema="live"
    )
    op.create_table(
        "live_event",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("received_at", when, nullable=False),
        sa.Column("change", sa.Text(), nullable=False),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=True),
        sa.Column("driver_id", sa.Text(), nullable=True),
        sa.Column("lap", sa.SmallInteger(), nullable=True),
        sa.Column("event_time_utc", when, nullable=True),
        sa.Column("available_at_utc", when, nullable=True),
        sa.Column("source_endpoint", sa.Text(), nullable=True),
        sa.Column("quality", jsonb, nullable=False),
        sa.Column("payload", jsonb, nullable=True),
        sa.Column("payload_sha256", sa.Text(), nullable=True),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_live_event_seq_positive")),
        sa.CheckConstraint(
            "(change = 'received' AND event_type IS NOT NULL AND event_time_utc IS NOT NULL"
            " AND payload IS NOT NULL AND payload_sha256 IS NOT NULL)"
            " OR (change = 'withdrawn' AND payload IS NULL)",
            name=op.f("ck_live_event_change_complete"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["live.live_run.run_id"], name=op.f("fk_live_event_run_id_live_run")
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_live_event")),
        schema="live",
    )
    op.execute(
        """
        CREATE FUNCTION live.refuse_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'rows of %.% are never rewritten', TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER never_rewritten BEFORE UPDATE ON live.live_event "
        "FOR EACH ROW EXECUTE FUNCTION live.refuse_update()"
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("live_event", schema="live")
    op.drop_index("ix_live_run_started_at", table_name="live_run", schema="live")
    op.drop_table("live_run", schema="live")
    op.execute("DROP FUNCTION live.refuse_update()")
