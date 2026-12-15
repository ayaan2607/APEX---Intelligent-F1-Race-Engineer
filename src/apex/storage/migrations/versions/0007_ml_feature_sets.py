"""Create the ml schema: feature-set definitions and per-session feature files.

``ml.feature_set`` records each feature set version with its column roles and a
hash of that definition; ``ml.feature_file`` indexes the Parquet file built for each
session, with the hash of the events it was built from and of the file itself.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15 02:38:05.201703
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.execute("CREATE SCHEMA ml")
    op.create_table(
        "feature_set",
        sa.Column("feature_set", sa.Text(), nullable=False),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("columns", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("definition_sha256", sa.Text(), nullable=False),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint("version >= 1", name=op.f("ck_feature_set_version_positive")),
        sa.PrimaryKeyConstraint("feature_set", "version", name=op.f("pk_feature_set")),
        schema="ml",
    )
    op.create_table(
        "feature_file",
        sa.Column("feature_set", sa.Text(), nullable=False),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("events_sha256", sa.Text(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column(
            "findings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("leakage_checks", sa.Integer(), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column("built_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "row_count >= 0 AND leakage_checks >= 0",
            name=op.f("ck_feature_file_counts_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["feature_set", "version"],
            ["ml.feature_set.feature_set", "ml.feature_set.version"],
            name=op.f("fk_feature_file_feature_set_version_feature_set"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_feature_file_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_feature_file_session_id_session"),
        ),
        sa.PrimaryKeyConstraint(
            "feature_set", "version", "session_id", name=op.f("pk_feature_file")
        ),
        schema="ml",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("feature_file", schema="ml")
    op.drop_table("feature_set", schema="ml")
    op.execute("DROP SCHEMA ml")
