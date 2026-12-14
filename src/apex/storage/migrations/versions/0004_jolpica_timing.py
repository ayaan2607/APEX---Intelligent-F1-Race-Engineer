"""Columns for Jolpica timing and start-time precedence.

Adds end-of-lap position to laps, stop number and local time to pit stops,
classification text, status and grid to results, and records which provider set
each session's start time.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14 18:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | None = None
depends_on: str | None = None

_PROVIDERS = "'fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived'"


def upgrade() -> None:
    """Apply this migration."""
    op.add_column("session", sa.Column("start_utc_source", sa.Text()), schema="ref")
    op.create_check_constraint(
        op.f("ck_session_start_utc_source"),
        "session",
        f"start_utc_source IN ({_PROVIDERS})",
        schema="ref",
    )
    op.add_column("lap", sa.Column("position", sa.SmallInteger()), schema="timing")
    op.create_check_constraint(
        op.f("ck_lap_position_positive"),
        "lap",
        "position IS NULL OR position >= 1",
        schema="timing",
    )
    op.add_column("pit_stop", sa.Column("stop_number", sa.SmallInteger()), schema="timing")
    op.add_column("pit_stop", sa.Column("time_local_raw", sa.Text()), schema="timing")
    op.create_check_constraint(
        op.f("ck_pit_stop_stop_number_positive"),
        "pit_stop",
        "stop_number IS NULL OR stop_number >= 1",
        schema="timing",
    )
    for name, column_type in (
        ("position_text", sa.Text()),
        ("status_raw", sa.Text()),
        ("grid", sa.SmallInteger()),
    ):
        op.add_column("session_result", sa.Column(name, column_type), schema="timing")
    op.create_check_constraint(
        op.f("ck_session_result_grid_non_negative"),
        "session_result",
        "grid IS NULL OR grid >= 0",
        schema="timing",
    )


def downgrade() -> None:
    """Revert this migration."""
    for name in ("grid", "status_raw", "position_text"):
        op.drop_column("session_result", name, schema="timing")
    op.drop_column("pit_stop", "time_local_raw", schema="timing")
    op.drop_column("pit_stop", "stop_number", schema="timing")
    op.drop_column("lap", "position", schema="timing")
    op.drop_column("session", "start_utc_source", schema="ref")
