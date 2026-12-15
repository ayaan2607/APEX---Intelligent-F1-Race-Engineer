"""Add ml.model_version: registered model versions and their provenance.

Each row records what a model was built from (configuration and its hash, feature
set version, hash of the feature files), the code version and seed, the evaluation
metrics, the saved artefact and its hash, and the MLflow run that logged it. The
same configuration, data and code is registered once.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-15 06:46:21.119263
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.create_table(
        "model_version",
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("spec", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("config", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("config_sha256", sa.Text(), nullable=False),
        sa.Column("feature_set", sa.Text(), nullable=False),
        sa.Column("feature_set_version", sa.SmallInteger(), nullable=False),
        sa.Column("training_data_sha256", sa.Text(), nullable=False),
        sa.Column("training_files", sa.Integer(), nullable=False),
        sa.Column("training_rows", sa.Integer(), nullable=False),
        sa.Column("metrics", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("artefact_path", sa.Text(), nullable=False),
        sa.Column("artefact_sha256", sa.Text(), nullable=False),
        sa.Column("code_version", sa.Text(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=False),
        sa.Column("mlflow_run_id", sa.Text(), nullable=True),
        sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "training_rows >= 0 AND training_files >= 0",
            name=op.f("ck_model_version_counts_non_negative"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_model_version_version_positive")),
        sa.ForeignKeyConstraint(
            ["feature_set", "feature_set_version"],
            ["ml.feature_set.feature_set", "ml.feature_set.version"],
            name=op.f("fk_model_version_feature_set_feature_set_version_feature_set"),
        ),
        sa.PrimaryKeyConstraint("model_name", "version", name=op.f("pk_model_version")),
        sa.UniqueConstraint(
            "model_name",
            "config_sha256",
            "training_data_sha256",
            "code_version",
            name=op.f(
                "uq_model_version_model_name_config_sha256_training_data_sha256_code_version"
            ),
        ),
        schema="ml",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("model_version", schema="ml")
