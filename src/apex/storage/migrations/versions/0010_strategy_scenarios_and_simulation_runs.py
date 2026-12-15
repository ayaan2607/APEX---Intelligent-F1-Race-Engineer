"""Strategy schema: scenarios and simulation runs.

``strategy.scenario`` holds a set of strategies for one race, labelled ACTUAL
(what the cars did), PREDICTED (assumed before the race) or HYPOTHETICAL (a
what-if), so predicted, actual and hypothetical outcomes are never mixed up.
``strategy.simulation_run`` records one simulation of a scenario: engine and
component model versions, seed, iterations, a hash of the full setup, the
assumptions and a summary of the result.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-15 11:22:36.678729
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.execute("CREATE SCHEMA strategy")
    op.create_table(
        "scenario",
        sa.Column("scenario_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("strategies", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("assumptions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('ACTUAL', 'PREDICTED', 'HYPOTHETICAL')", name=op.f("ck_scenario_kind_valid")
        ),
        sa.ForeignKeyConstraint(
            ["event_id"], ["ref.event.event_id"], name=op.f("fk_scenario_event_id_event")
        ),
        sa.PrimaryKeyConstraint("scenario_id", name=op.f("pk_scenario")),
        schema="strategy",
    )
    op.create_table(
        "simulation_run",
        sa.Column("simulation_run_id", sa.UUID(), nullable=False),
        sa.Column("scenario_id", sa.UUID(), nullable=False),
        sa.Column("engine_version", sa.SmallInteger(), nullable=False),
        sa.Column("model_versions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("iterations", sa.Integer(), nullable=False),
        sa.Column("deterministic", sa.Boolean(), nullable=False),
        sa.Column("setup_sha256", sa.Text(), nullable=False),
        sa.Column("assumptions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("started_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("finished_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint("iterations >= 1", name=op.f("ck_simulation_run_iterations_positive")),
        sa.ForeignKeyConstraint(
            ["scenario_id"],
            ["strategy.scenario.scenario_id"],
            name=op.f("fk_simulation_run_scenario_id_scenario"),
        ),
        sa.PrimaryKeyConstraint("simulation_run_id", name=op.f("pk_simulation_run")),
        schema="strategy",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("simulation_run", schema="strategy")
    op.drop_table("scenario", schema="strategy")
    op.execute("DROP SCHEMA strategy")
