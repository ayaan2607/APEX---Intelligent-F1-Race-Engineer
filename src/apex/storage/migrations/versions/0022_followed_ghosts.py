"""Ghosts that follow a run (Milestone 34).

``live.ghost_follow`` holds the ghosts asked for in a run and what became of them; a run that
was started from the command line is reached the same way. ``strategy.ghost_scenario`` gains
``run_id`` and the world ``followed``; ``strategy.ghost_result`` gains the lap and race time up
to which facts were known. No row is changed: the new columns are null for existing ghosts.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-23 20:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | None = None
depends_on: str | None = None

CHECK = "ck_ghost_scenario_world_known"
OLD = "world IN ('hindsight', 'as_known_then', 'rivals_react', 'drawn_neutralisations')"
NEW = (
    "world IN ('hindsight', 'as_known_then', 'rivals_react', 'drawn_neutralisations', 'followed')"
)
UTC = sa.TIMESTAMP(timezone=True)


def upgrade() -> None:
    """Apply this migration."""
    uuid = postgresql.UUID(as_uuid=True)
    op.add_column("ghost_scenario", sa.Column("run_id", uuid, nullable=True), schema="strategy")
    op.create_foreign_key(
        op.f("fk_ghost_scenario_run_id_live_run"),
        "ghost_scenario",
        "live_run",
        ["run_id"],
        ["run_id"],
        source_schema="strategy",
        referent_schema="live",
    )
    op.drop_constraint(op.f(CHECK), "ghost_scenario", schema="strategy", type_="check")
    op.create_check_constraint(op.f(CHECK), "ghost_scenario", NEW, schema="strategy")
    op.create_check_constraint(
        op.f("ck_ghost_scenario_followed_in_a_run"),
        "ghost_scenario",
        "(world = 'followed') = (run_id IS NOT NULL)",
        schema="strategy",
    )
    op.add_column("ghost_result", sa.Column("known_lap", sa.SmallInteger()), schema="strategy")
    op.add_column("ghost_result", sa.Column("known_at", UTC), schema="strategy")
    op.create_check_constraint(
        op.f("ck_ghost_result_known_complete"),
        "ghost_result",
        "(known_lap IS NULL) = (known_at IS NULL)",
        schema="strategy",
    )
    op.create_table(
        "ghost_follow",
        sa.Column("ghost_follow_id", uuid, nullable=False),
        sa.Column("run_id", uuid, nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("plan", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("asked_at", UTC, nullable=False),
        sa.Column("stop_asked", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("ghost_scenario_id", uuid, nullable=True),
        sa.Column("changed_at", UTC, nullable=False),
        sa.CheckConstraint(
            "status IN ('asked', 'following', 'refused', 'ended')",
            name=op.f("ck_ghost_follow_status_known"),
        ),
        sa.CheckConstraint(
            "status NOT IN ('refused', 'ended') OR reason IS NOT NULL",
            name=op.f("ck_ghost_follow_end_has_reason"),
        ),
        sa.CheckConstraint(
            "status <> 'following' OR ghost_scenario_id IS NOT NULL",
            name=op.f("ck_ghost_follow_following_has_scenario"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["live.live_run.run_id"], name=op.f("fk_ghost_follow_run_id_live_run")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_ghost_follow_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ghost_scenario_id"],
            ["strategy.ghost_scenario.ghost_scenario_id"],
            name=op.f("fk_ghost_follow_ghost_scenario_id_ghost_scenario"),
        ),
        sa.PrimaryKeyConstraint("ghost_follow_id", name=op.f("pk_ghost_follow")),
        schema="live",
    )
    op.create_index(op.f("ix_ghost_follow_run_id"), "ghost_follow", ["run_id"], schema="live")


def downgrade() -> None:
    """Revert this migration (refused while a followed ghost is stored)."""
    op.drop_table("ghost_follow", schema="live")
    op.drop_constraint(
        op.f("ck_ghost_result_known_complete"), "ghost_result", schema="strategy", type_="check"
    )
    op.drop_column("ghost_result", "known_at", schema="strategy")
    op.drop_column("ghost_result", "known_lap", schema="strategy")
    op.drop_constraint(
        op.f("ck_ghost_scenario_followed_in_a_run"),
        "ghost_scenario",
        schema="strategy",
        type_="check",
    )
    op.drop_constraint(op.f(CHECK), "ghost_scenario", schema="strategy", type_="check")
    op.create_check_constraint(op.f(CHECK), "ghost_scenario", OLD, schema="strategy")
    op.drop_constraint(
        op.f("fk_ghost_scenario_run_id_live_run"),
        "ghost_scenario",
        schema="strategy",
        type_="foreignkey",
    )
    op.drop_column("ghost_scenario", "run_id", schema="strategy")
