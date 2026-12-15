"""Strategy schema: M07 joint decisions for two teammates.

``strategy.team_evaluation`` records the recommended next pit actions of both cars of a
team at the end of a lap, what each car gains or pays compared with deciding for each
car alone, every pair compared, and the championship standings before the race. The
database refuses a recommendation that breaks its own driver limit.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-15 23:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "team_evaluation",
        sa.Column("team_evaluation_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("team_id", sa.Text(), nullable=False),
        sa.Column("driver_1_id", sa.Text(), nullable=False),
        sa.Column("driver_2_id", sa.Text(), nullable=False),
        sa.Column("track_status", sa.Text(), nullable=False),
        sa.Column("coordinated", sa.Boolean(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("action_1", sa.Text(), nullable=False),
        sa.Column("action_2", sa.Text(), nullable=False),
        *(
            sa.Column(name, sa.Double(), nullable=False)
            for name in ("team_points", "gain", "gain_se", "change_1", "change_2", "driver_limit")
        ),
        *(
            sa.Column(name, jsonb, nullable=False)
            for name in ("options", "sensitivity", "championship", "model_versions")
        ),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("iterations", sa.Integer(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("assumptions", jsonb, nullable=False),
        sa.Column("cutoff_utc", when, nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_team_evaluation_{name}"))
            for name, condition in (
                ("lap_positive", "lap >= 1"),
                ("two_cars", "driver_1_id <> driver_2_id"),
                ("iterations_positive", "iterations >= 1"),
                ("gain_range", "gain >= 0 AND gain_se >= 0"),
                ("gain_needs_coordination", "coordinated OR gain = 0"),
                ("driver_limit_range", "driver_limit >= 0"),
                (
                    "within_driver_limit",
                    "change_1 >= -driver_limit AND change_2 >= -driver_limit",
                ),
            )
        ),
        *(
            sa.ForeignKeyConstraint(
                [column],
                [f"ref.{table}.{table}_id"],
                name=op.f(f"fk_team_evaluation_{column}_{table}"),
            )
            for column, table in (
                ("event_id", "event"),
                ("team_id", "team"),
                ("driver_1_id", "driver"),
                ("driver_2_id", "driver"),
            )
        ),
        sa.PrimaryKeyConstraint("team_evaluation_id", name=op.f("pk_team_evaluation")),
        schema="strategy",
    )
    op.create_index(
        "ix_team_evaluation_event_id_lap_team_id",
        "team_evaluation",
        ["event_id", "lap", "team_id"],
        unique=False,
        schema="strategy",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index(
        "ix_team_evaluation_event_id_lap_team_id",
        table_name="team_evaluation",
        schema="strategy",
    )
    op.drop_table("team_evaluation", schema="strategy")
