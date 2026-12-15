"""Strategy schema: M06 competitor profiles.

``strategy.competitor_profile`` records one rival of a focus car at the end of a lap.
Facts, inferences, predictions and what is unknown are separate columns, so a stored
prediction can never be read as an observation.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-15 21:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "competitor_profile",
        sa.Column("competitor_profile_id", sa.UUID(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("focus_driver_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("track_status", sa.Text(), nullable=False),
        sa.Column("p_stop_5", sa.Double(), nullable=False),
        sa.Column("next_stop_lap", sa.SmallInteger(), nullable=True),
        sa.Column("facts", jsonb, nullable=False),
        sa.Column("inferences", jsonb, nullable=False),
        sa.Column("predictions", jsonb, nullable=False),
        sa.Column("unknown", jsonb, nullable=False),
        sa.Column("model_versions", jsonb, nullable=False),
        sa.Column("assumptions", jsonb, nullable=False),
        sa.Column("cutoff_utc", when, nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_competitor_profile_{name}"))
            for name, condition in (
                ("lap_positive", "lap >= 1"),
                ("position_positive", "position >= 1"),
                ("two_cars", "focus_driver_id <> driver_id"),
                ("p_stop_5_range", "p_stop_5 >= 0 AND p_stop_5 <= 1"),
                ("stop_after_lap", "next_stop_lap IS NULL OR next_stop_lap > lap"),
            )
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["ref.event.event_id"],
            name=op.f("fk_competitor_profile_event_id_event"),
        ),
        sa.ForeignKeyConstraint(
            ["focus_driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_competitor_profile_focus_driver_id_driver"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_competitor_profile_driver_id_driver"),
        ),
        sa.PrimaryKeyConstraint("competitor_profile_id", name=op.f("pk_competitor_profile")),
        schema="strategy",
    )
    op.create_index(
        "ix_competitor_profile_event_id_lap_driver_id",
        "competitor_profile",
        ["event_id", "lap", "driver_id"],
        unique=False,
        schema="strategy",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index(
        "ix_competitor_profile_event_id_lap_driver_id",
        table_name="competitor_profile",
        schema="strategy",
    )
    op.drop_table("competitor_profile", schema="strategy")
