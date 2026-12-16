"""Strategy schema: recommendations, their alternatives and their audit.

``strategy.recommendation`` holds the advice given at one moment of a race with everything
needed to explain it, or the reason why there was none. ``recommendation_alternative``
holds the options compared. Both are never rewritten: a trigger refuses updates. What is
found later (inputs corrected since, what really happened) goes to
``recommendation_audit``.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-16 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | None = None
depends_on: str | None = None

FROZEN = ("recommendation", "recommendation_alternative")


def upgrade() -> None:
    """Apply this migration."""
    jsonb = postgresql.JSONB(astext_type=sa.Text())
    when = postgresql.TIMESTAMP(timezone=True)
    op.create_table(
        "recommendation",
        sa.Column("recommendation_id", sa.UUID(), nullable=False),
        sa.Column("run_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("team_id", sa.Text(), nullable=True),
        sa.Column("driver_1_id", sa.Text(), nullable=False),
        sa.Column("driver_2_id", sa.Text(), nullable=True),
        sa.Column("lap", sa.SmallInteger(), nullable=False),
        sa.Column("moment_utc", when, nullable=False),
        sa.Column("triggers", jsonb, nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("withheld_reason", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=True),
        sa.Column("expected_points", sa.Double(), nullable=True),
        sa.Column("race_state", jsonb, nullable=False),
        *(sa.Column(name, jsonb, nullable=True) for name in ("benefit", "risk", "uncertainty")),
        *(
            sa.Column(name, jsonb, nullable=False)
            for name in (
                "competitors",
                "assumptions",
                "reasons",
                "change_conditions",
                "versions",
                "unknown",
            )
        ),
        sa.Column("state_hash", sa.Text(), nullable=False),
        sa.Column("inputs_sha256", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        *(
            sa.CheckConstraint(condition, name=op.f(f"ck_recommendation_{name}"))
            for name, condition in (
                ("mode_known", "mode IN ('live', 'replay', 'simulated')"),
                ("subject_known", "subject IN ('car', 'team')"),
                ("team_named", "(subject = 'team') = (team_id IS NOT NULL)"),
                (
                    "drivers_match_subject",
                    "(subject = 'team') = (driver_2_id IS NOT NULL) "
                    "AND driver_1_id <> driver_2_id",
                ),
                ("lap_positive", "lap >= 1"),
                (
                    "action_or_reason",
                    "(status = 'issued' AND action IS NOT NULL AND withheld_reason IS NULL) OR "
                    "(status = 'withheld' AND action IS NULL AND withheld_reason IS NOT NULL)",
                ),
            )
        ),
        *(
            sa.ForeignKeyConstraint(
                [column],
                [f"ref.{table}.{table}_id"],
                name=op.f(f"fk_recommendation_{column}_{table}"),
            )
            for column, table in (
                ("session_id", "session"),
                ("team_id", "team"),
                ("driver_1_id", "driver"),
                ("driver_2_id", "driver"),
            )
        ),
        sa.PrimaryKeyConstraint("recommendation_id", name=op.f("pk_recommendation")),
        schema="strategy",
    )
    op.create_index(
        "ix_recommendation_session_id_run_id_moment_utc",
        "recommendation",
        ["session_id", "run_id", "moment_utc"],
        unique=False,
        schema="strategy",
    )
    op.create_table(
        "recommendation_alternative",
        sa.Column("recommendation_id", sa.UUID(), nullable=False),
        sa.Column("rank", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("plan", jsonb, nullable=False),
        *(
            sa.Column(name, sa.Double(), nullable=False)
            for name in ("points", "position", "difference", "standard_error")
        ),
        sa.Column("detail", jsonb, nullable=False),
        sa.CheckConstraint("rank >= 1", name=op.f("ck_recommendation_alternative_rank_positive")),
        sa.ForeignKeyConstraint(
            ["recommendation_id"],
            ["strategy.recommendation.recommendation_id"],
            name=op.f("fk_recommendation_alternative_recommendation_id_recommendation"),
        ),
        sa.PrimaryKeyConstraint(
            "recommendation_id", "rank", name=op.f("pk_recommendation_alternative")
        ),
        schema="strategy",
    )
    op.create_table(
        "recommendation_audit",
        sa.Column("recommendation_audit_id", sa.UUID(), nullable=False),
        sa.Column("recommendation_id", sa.UUID(), nullable=False),
        sa.Column("check", sa.Text(), nullable=False),
        sa.Column("result", sa.Text(), nullable=False),
        sa.Column("detail", jsonb, nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("created_at", when, nullable=False),
        sa.CheckConstraint(
            "(\"check\" = 'inputs' AND result IN ('unchanged', 'incomplete', 'changed')) OR "
            "(\"check\" = 'outcome' AND result IN ('same', 'different', 'not_comparable'))",
            name=op.f("ck_recommendation_audit_result_known"),
        ),
        sa.ForeignKeyConstraint(
            ["recommendation_id"],
            ["strategy.recommendation.recommendation_id"],
            name=op.f("fk_recommendation_audit_recommendation_id_recommendation"),
        ),
        sa.PrimaryKeyConstraint("recommendation_audit_id", name=op.f("pk_recommendation_audit")),
        schema="strategy",
    )
    op.create_index(
        "ix_recommendation_audit_recommendation_id",
        "recommendation_audit",
        ["recommendation_id"],
        unique=False,
        schema="strategy",
    )
    op.execute(
        """
        CREATE FUNCTION strategy.refuse_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'rows of %.% are never rewritten', TG_TABLE_SCHEMA, TG_TABLE_NAME;
        END
        $$
        """
    )
    for table in FROZEN:
        op.execute(
            f"CREATE TRIGGER never_rewritten BEFORE UPDATE ON strategy.{table} "
            "FOR EACH ROW EXECUTE FUNCTION strategy.refuse_update()"
        )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_index(
        "ix_recommendation_audit_recommendation_id",
        table_name="recommendation_audit",
        schema="strategy",
    )
    op.drop_table("recommendation_audit", schema="strategy")
    op.drop_table("recommendation_alternative", schema="strategy")
    op.drop_index(
        "ix_recommendation_session_id_run_id_moment_utc",
        table_name="recommendation",
        schema="strategy",
    )
    op.drop_table("recommendation", schema="strategy")
    op.execute("DROP FUNCTION strategy.refuse_update()")
