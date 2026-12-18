"""Hash the files a model's loader reads beside its artefact.

Boosted models save their trees in ``booster.joblib`` next to ``model.json``. Until now
only ``model.json`` was hashed, so a changed tree file loaded without notice.
``companion_sha256`` maps each such file's name to its SHA-256; it is null for models
without one. Versions registered before this migration get their hashes recorded by
``apex models record-hashes``.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-18 12:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.add_column(
        "model_version",
        sa.Column(
            "companion_sha256",
            postgresql.JSONB(astext_type=sa.Text(), none_as_null=True),
            nullable=True,
        ),
        schema="ml",
    )


def downgrade() -> None:
    """Revert this migration (the recorded hashes are dropped)."""
    op.drop_column("model_version", "companion_sha256", schema="ml")
