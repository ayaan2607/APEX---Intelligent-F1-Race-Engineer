"""Add session.scheduled_date and the 'unconfirmed' session lifecycle.

Jolpica lists some sessions (e.g. 2021) with a date but no time, so the date is kept
separately from start_utc. 'unconfirmed' marks past sessions that no source has yet
confirmed took place.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None

_OLD = "lifecycle IN ('scheduled', 'completed', 'cancelled')"
_NEW = "lifecycle IN ('scheduled', 'completed', 'cancelled', 'unconfirmed')"
_DATE_MATCHES = (
    "start_utc IS NULL OR scheduled_date IS NULL "
    "OR scheduled_date = (start_utc AT TIME ZONE 'UTC')::date"
)


def upgrade() -> None:
    """Apply this migration."""
    op.add_column("session", sa.Column("scheduled_date", sa.Date(), nullable=True), schema="ref")
    op.drop_constraint(op.f("ck_session_lifecycle"), "session", schema="ref", type_="check")
    op.create_check_constraint(op.f("ck_session_lifecycle"), "session", _NEW, schema="ref")
    op.create_check_constraint(
        op.f("ck_session_date_matches_start"), "session", _DATE_MATCHES, schema="ref"
    )


def downgrade() -> None:
    """Revert this migration. Fails if any session is 'unconfirmed'."""
    op.drop_constraint(
        op.f("ck_session_date_matches_start"), "session", schema="ref", type_="check"
    )
    op.drop_constraint(op.f("ck_session_lifecycle"), "session", schema="ref", type_="check")
    op.create_check_constraint(op.f("ck_session_lifecycle"), "session", _OLD, schema="ref")
    op.drop_column("session", "scheduled_date", schema="ref")
