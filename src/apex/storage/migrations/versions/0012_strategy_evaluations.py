"""Strategy schema: M05 strategy evaluations.

``strategy.strategy_evaluation`` records one pit decision of a car at the end of a
lap: the recommended next action and its simulated outcome, every alternative that
reached the last simulation round, the sensitivity to changed assumptions, the model
and engine versions, the simulation settings and the cutoff time of the information
the race state used.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-15 20:30:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "strategy_evaluation",
        sa.Column("strategy_evaluation_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("track_status", sa.Text(), nullable=False),
        sa.Column("context", jsonb, nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("next_stop_lap", sa.SmallInteger(), nullable=True),
        sa.Column("next_compound", sa.Text(), nullable=True),
        sa.Column("expected_points", sa.Double(), nullable=False),
        sa.Column("expected_position", sa.Double(), nullable=False),
        sa.Column("p_gain", sa.Double(), nullable=False),
        sa.Column("p_lose", sa.Double(), nullable=False),
        sa.Column("worst_points", sa.Double(), nullable=False),
        sa.Column("tied_options", sa.SmallInteger(), nullable=False),
        sa.Column("options", jsonb, nullable=False),
        sa.Column("sensitivity", jsonb, nullable=False),
        sa.Column("model_versions", jsonb, nullable=False),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("iterations", sa.Integer(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("assumptions", jsonb, nullable=False),
        sa.Column("cutoff_utc", when, nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_strategy_evaluation_{name}"))
            for name, condition in (
                ("lap_positive", "lap >= 1"),
                ("position_positive", "position >= 1"),
                ("iterations_positive", "iterations >= 1"),
                ("tied_options_range", "tied_options >= 0"),
                ("stop_together", "(next_stop_lap IS NULL) = (next_compound IS NULL)"),
                ("stop_after_lap", "next_stop_lap IS NULL OR next_stop_lap > lap"),
                ("p_gain_range", "p_gain >= 0 AND p_gain <= 1"),
                ("p_lose_range", "p_lose >= 0 AND p_lose <= 1"),
            )
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["ref.event.event_id"],
            name=op.f("fk_strategy_evaluation_event_id_event"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_strategy_evaluation_driver_id_driver"),
        ),
        sa.PrimaryKeyConstraint("strategy_evaluation_id", name=op.f("pk_strategy_evaluation")),
        schema="strategy",
    )
    op.create_index(
        "ix_strategy_evaluation_event_id_lap_driver_id",
        "strategy_evaluation",
        ["event_id", "lap", "driver_id"],
        unique=False,
        schema="strategy",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index(
        "ix_strategy_evaluation_event_id_lap_driver_id",
        table_name="strategy_evaluation",
        schema="strategy",
    )
    op.drop_table("strategy_evaluation", schema="strategy")
