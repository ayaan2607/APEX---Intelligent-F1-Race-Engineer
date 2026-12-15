"""Strategy schema: M04 pit windows.

``strategy.pit_window`` records one undercut or overcut window of a focus car
against a rival at the end of a lap: the earliest, strongest and latest laps,
the expected gain and risks at the strongest lap, every candidate lap's numbers,
the model and engine versions, the simulation settings and the cutoff time of
the information the race state used.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-15 14:37:51.721242
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.create_table(
        "pit_window",
        sa.Column("pit_window_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("focus_driver_id", sa.Text(), nullable=False),
        sa.Column("rival_driver_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("gap_s", sa.Double(), nullable=False),
        sa.Column("earliest_lap", sa.SmallInteger(), nullable=True),
        sa.Column("strongest_lap", sa.SmallInteger(), nullable=True),
        sa.Column("latest_lap", sa.SmallInteger(), nullable=True),
        sa.Column("rival_plan_lap", sa.SmallInteger(), nullable=True),
        sa.Column("expected_gain_s", sa.Double(), nullable=True),
        sa.Column("p_gain", sa.Double(), nullable=True),
        sa.Column("traffic_risk", sa.Double(), nullable=True),
        sa.Column("response_probability", sa.Double(), nullable=True),
        sa.Column("response_risk", sa.Double(), nullable=True),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_versions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("iterations", sa.Integer(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("assumptions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cutoff_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('undercut', 'overcut')", name=op.f("ck_pit_window_kind_valid")
        ),
        sa.CheckConstraint(
            "(earliest_lap IS NULL) = (strongest_lap IS NULL) AND (strongest_lap IS NULL) = (latest_lap IS NULL)",
            name=op.f("ck_pit_window_window_together"),
        ),
        sa.CheckConstraint(
            "earliest_lap IS NULL OR (lap < earliest_lap AND earliest_lap <= strongest_lap AND strongest_lap <= latest_lap)",
            name=op.f("ck_pit_window_window_ordered"),
        ),
        sa.CheckConstraint(
            "focus_driver_id <> rival_driver_id", name=op.f("ck_pit_window_two_cars")
        ),
        sa.CheckConstraint("iterations >= 1", name=op.f("ck_pit_window_iterations_positive")),
        sa.CheckConstraint("lap >= 1", name=op.f("ck_pit_window_lap_positive")),
        sa.CheckConstraint(
            "p_gain IS NULL OR (p_gain >= 0 AND p_gain <= 1)",
            name=op.f("ck_pit_window_p_gain_range"),
        ),
        sa.CheckConstraint(
            "response_probability IS NULL OR (response_probability >= 0 AND response_probability <= 1)",
            name=op.f("ck_pit_window_response_probability_range"),
        ),
        sa.CheckConstraint(
            "traffic_risk IS NULL OR (traffic_risk >= 0 AND traffic_risk <= 1)",
            name=op.f("ck_pit_window_traffic_risk_range"),
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["ref.event.event_id"], name=op.f("fk_pit_window_event_id_event")
        ),
        sa.ForeignKeyConstraint(
            ["focus_driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_pit_window_focus_driver_id_driver"),
        ),
        sa.ForeignKeyConstraint(
            ["rival_driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_pit_window_rival_driver_id_driver"),
        ),
        sa.PrimaryKeyConstraint("pit_window_id", name=op.f("pk_pit_window")),
        schema="strategy",
    )
    op.create_index(
        "ix_pit_window_event_id_lap_focus_driver_id",
        "pit_window",
        ["event_id", "lap", "focus_driver_id"],
        unique=False,
        schema="strategy",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index(
        "ix_pit_window_event_id_lap_focus_driver_id", table_name="pit_window", schema="strategy"
    )
    op.drop_table("pit_window", schema="strategy")
