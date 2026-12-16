"""Live schema: alerts, and what became of each recommendation.

Both tables are lists of changes in the order they happened and are never rewritten.
``live.alert`` has one row when an alert is raised and one when it ends.
``live.advice_status`` has one row per status of a recommendation, which itself stays as it
was issued in ``strategy.recommendation``.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-16 21:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | None = None
depends_on: str | None = None

TABLES = ("alert", "advice_status")


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "alert",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("change", sa.Text(), nullable=False),
        sa.Column("at", when, nullable=False),
        sa.Column("alert_seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("about", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=True),
        sa.Column("urgency", sa.Text(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("valid_until", when, nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("detail", jsonb, nullable=False),
        sa.Column("recommendation_id", sa.UUID(), nullable=True),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_alert_seq_positive")),
        sa.CheckConstraint(
            "(change = 'raised' AND alert_seq = seq) OR (change = 'ended' AND alert_seq < seq)",
            name=op.f("ck_alert_change_known"),
        ),
        sa.CheckConstraint(
            "kind IN ('pit_now', 'track_status', 'undercut_threat', 'undercut_chance',"
            " 'rival_stop', 'penalty', 'rain', 'pace_loss', 'data_problem')",
            name=op.f("ck_alert_kind_known"),
        ),
        sa.CheckConstraint(
            "urgency IN ('act', 'watch', 'info')", name=op.f("ck_alert_urgency_known")
        ),
        sa.CheckConstraint(
            "basis IN ('fact', 'prediction', 'data')", name=op.f("ck_alert_basis_known")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["live.live_run.run_id"], name=op.f("fk_alert_run_id_live_run")
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "alert_seq"],
            ["live.alert.run_id", "live.alert.seq"],
            name=op.f("fk_alert_run_id_alert_seq_alert"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_alert_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["recommendation_id"],
            ["strategy.recommendation.recommendation_id"],
            name=op.f("fk_alert_recommendation_id_recommendation"),
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_alert")),
        schema="live",
    )
    op.create_table(
        "advice_status",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("recommendation_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("at", when, nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("asked_at", when, nullable=True),
        sa.Column("valid_until", when, nullable=True),
        sa.Column("act_by", when, nullable=True),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_advice_status_seq_positive")),
        sa.CheckConstraint(
            "(status = 'in_force' AND asked_at IS NOT NULL AND asked_at <= at"
            " AND valid_until IS NOT NULL)"
            " OR (status IN ('replaced', 'followed', 'expired', 'withdrawn')"
            " AND asked_at IS NULL AND valid_until IS NULL AND act_by IS NULL)",
            name=op.f("ck_advice_status_status_complete"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["live.live_run.run_id"], name=op.f("fk_advice_status_run_id_live_run")
        ),
        sa.ForeignKeyConstraint(
            ["recommendation_id"],
            ["strategy.recommendation.recommendation_id"],
            name=op.f("fk_advice_status_recommendation_id_recommendation"),
        ),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_advice_status")),
        schema="live",
    )
    op.create_index(
        "ix_advice_status_recommendation_id",
        "advice_status",
        ["recommendation_id"],
        unique=False,
        schema="live",
    )
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER never_rewritten BEFORE UPDATE ON live.{table} "
            "FOR EACH ROW EXECUTE FUNCTION live.refuse_update()"
        )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index("ix_advice_status_recommendation_id", table_name="advice_status", schema="live")
    op.drop_table("advice_status", schema="live")
    op.drop_table("alert", schema="live")
