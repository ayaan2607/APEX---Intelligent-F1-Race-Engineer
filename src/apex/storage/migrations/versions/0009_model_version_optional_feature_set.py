"""Allow ml.model_version rows without a feature set.

Models built directly from the timing tables (pit loss, weather) use no feature
set; their rows leave ``feature_set`` and ``feature_set_version`` null, and their
``training_data_sha256`` hashes the timing rows they were built from. The foreign
key still applies when a feature set is recorded, and both columns must be null or
set together.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-15 12:00:00.000000
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.alter_column(
        "model_version", "feature_set", existing_type=sa.Text(), nullable=True, schema="ml"
    )
    op.alter_column(
        "model_version",
        "feature_set_version",
        existing_type=sa.SmallInteger(),
        nullable=True,
        schema="ml",
    )
    op.create_check_constraint(
        op.f("ck_model_version_feature_set_together"),
        "model_version",
        "(feature_set IS NULL) = (feature_set_version IS NULL)",
        schema="ml",
    )


def downgrade() -> None:
    """Revert this migration (fails while rows without a feature set exist)."""
    op.drop_constraint(
        op.f("ck_model_version_feature_set_together"), "model_version", schema="ml", type_="check"
    )
    op.alter_column(
        "model_version",
        "feature_set_version",
        existing_type=sa.SmallInteger(),
        nullable=False,
        schema="ml",
    )
    op.alter_column(
        "model_version", "feature_set", existing_type=sa.Text(), nullable=False, schema="ml"
    )
