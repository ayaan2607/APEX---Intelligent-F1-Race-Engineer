"""Live schema: the current picture of a run, and replays stored like other runs.

``live.run_board`` has one row per run with the race picture shown to people. It is
rewritten about once a second and says nothing the run's other tables do not back up; the
history is in those. ``alive_at`` is renewed even while a calculation holds up the race, so a
run that died can be told from a busy one.

A replay reads APEX's own events, so its ``live.live_run`` row has no provider session key.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-17 06:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text(), none_as_null=True)
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "run_board",
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("request", jsonb, nullable=False),
        sa.Column("alive_at", when, nullable=False),
        sa.Column("built_at", when, nullable=True),
        sa.Column("board", jsonb, nullable=True),
        sa.CheckConstraint(
            "(board IS NULL) = (built_at IS NULL)", name=op.f("ck_run_board_board_dated")
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["live.live_run.run_id"], name=op.f("fk_run_board_run_id_live_run")
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_run_board")),
        schema="live",
    )
    op.alter_column("live_run", "provider_session_key", nullable=True, schema="live")
    op.create_check_constraint(
        op.f("ck_live_run_feed_has_session_key"),
        "live_run",
        "mode = 'replay' OR provider_session_key IS NOT NULL",
        schema="live",
    )


def downgrade() -> None:
    """Revert this migration. Fails while replays without a session key are stored."""
    op.drop_constraint(
        op.f("ck_live_run_feed_has_session_key"), "live_run", schema="live", type_="check"
    )
    op.alter_column("live_run", "provider_session_key", nullable=False, schema="live")
    op.drop_table("run_board", schema="live")
