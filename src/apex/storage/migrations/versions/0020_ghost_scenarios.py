"""Ghost Simulation: scenarios and their results (Milestone 30).

``strategy.ghost_scenario`` holds one ghost: a car, the lap it branches from, its stops after
that lap, the world it is simulated in, iterations and seed. ``strategy.ghost_result`` holds
each calculation of it with the race state it started from, the model and engine versions
and the simulated timelines, always labelled HYPOTHETICAL. Neither is ever rewritten: the
trigger of migration 0015 refuses updates. A revision or copy is a new scenario that names
its parent.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | None = None
depends_on: str | None = None

FROZEN = ("ghost_scenario", "ghost_result")


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "ghost_scenario",
        sa.Column("ghost_scenario_id", sa.UUID(), nullable=False),
        sa.Column("parent_id", sa.UUID(), nullable=True),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("branch_lap", sa.SmallInteger(), nullable=False),
        sa.Column("world", sa.Text(), nullable=False),
        sa.Column("plan", jsonb, nullable=False),
        sa.Column("iterations", sa.Integer(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("scenario_version", sa.SmallInteger(), nullable=False),
        sa.Column("definition_sha256", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_ghost_scenario_{name}"))
            for name, condition in (
                ("branch_lap_positive", "branch_lap >= 1"),
                ("world_known", "world IN ('hindsight', 'as_known_then')"),
                ("iterations_in_range", "iterations BETWEEN 1 AND 20000"),
                ("not_own_parent", "parent_id IS NULL OR parent_id <> ghost_scenario_id"),
            )
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["strategy.ghost_scenario.ghost_scenario_id"],
            name=op.f("fk_ghost_scenario_parent_id_ghost_scenario"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_ghost_scenario_session_id_session"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_ghost_scenario_driver_id_driver"),
        ),
        sa.PrimaryKeyConstraint("ghost_scenario_id", name=op.f("pk_ghost_scenario")),
        schema="strategy",
    )
    op.create_index(
        "ix_ghost_scenario_session_id",
        "ghost_scenario",
        ["session_id"],
        unique=False,
        schema="strategy",
    )
    op.create_table(
        "ghost_result",
        sa.Column("ghost_result_id", sa.UUID(), nullable=False),
        sa.Column("ghost_scenario_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("snapshot", jsonb, nullable=False),
        sa.Column("snapshot_sha256", sa.Text(), nullable=False),
        sa.Column("result", jsonb, nullable=False),
        sa.Column("model_versions", jsonb, nullable=False),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("ghost_version", sa.SmallInteger(), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("seconds", sa.Double(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        sa.CheckConstraint(
            "label = 'HYPOTHETICAL'", name=op.f("ck_ghost_result_label_hypothetical")
        ),
        sa.CheckConstraint("seconds >= 0", name=op.f("ck_ghost_result_seconds_non_negative")),
        sa.ForeignKeyConstraint(
            ["ghost_scenario_id"],
            ["strategy.ghost_scenario.ghost_scenario_id"],
            name=op.f("fk_ghost_result_ghost_scenario_id_ghost_scenario"),
        ),
        sa.PrimaryKeyConstraint("ghost_result_id", name=op.f("pk_ghost_result")),
        schema="strategy",
    )
    op.create_index(
        "ix_ghost_result_ghost_scenario_id",
        "ghost_result",
        ["ghost_scenario_id"],
        unique=False,
        schema="strategy",
    )
    for table in FROZEN:
        op.execute(
            f"CREATE TRIGGER never_rewritten BEFORE UPDATE ON strategy.{table} "
            "FOR EACH ROW EXECUTE FUNCTION strategy.refuse_update()"
        )


def downgrade() -> None:
    """Revert this migration (stored ghosts are dropped)."""
    op.drop_index(
        "ix_ghost_result_ghost_scenario_id", table_name="ghost_result", schema="strategy"
    )
    op.drop_table("ghost_result", schema="strategy")
    op.drop_index("ix_ghost_scenario_session_id", table_name="ghost_scenario", schema="strategy")
    op.drop_table("ghost_scenario", schema="strategy")
