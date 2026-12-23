"""Ghost Simulation: interventions and two more worlds (Milestone 31).

``strategy.ghost_scenario`` gains ``interventions``: a stop placed against a named rival, a
stop that depends on a safety car or VSC, and the teammate's stops with an optional team
order (``{}`` for none, so every existing row keeps its meaning). The world check also allows
``rivals_react`` (rivals follow the stop policy, real neutralisations) and
``drawn_neutralisations`` (real rival stops, drawn neutralisations). No row is changed.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-23 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | None = None
depends_on: str | None = None

CHECK = "ck_ghost_scenario_world_known"
OLD = "world IN ('hindsight', 'as_known_then')"
NEW = "world IN ('hindsight', 'as_known_then', 'rivals_react', 'drawn_neutralisations')"


def upgrade() -> None:
    """Apply this migration."""
    op.add_column(
        "ghost_scenario",
        sa.Column(
            "interventions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="{}",
            nullable=False,
        ),
        schema="strategy",
    )
    op.drop_constraint(op.f(CHECK), "ghost_scenario", schema="strategy", type_="check")
    op.create_check_constraint(op.f(CHECK), "ghost_scenario", NEW, schema="strategy")


def downgrade() -> None:
    """Revert this migration (refused while a scenario uses a new world)."""
    op.drop_constraint(op.f(CHECK), "ghost_scenario", schema="strategy", type_="check")
    op.create_check_constraint(op.f(CHECK), "ghost_scenario", OLD, schema="strategy")
    op.drop_column("ghost_scenario", "interventions", schema="strategy")
